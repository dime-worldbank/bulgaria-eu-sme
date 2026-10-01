"""A small offline Bulgarian-to-English translator."""

import hashlib
import re
import shutil
import ssl
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_NAME = 'translate-bg_en-1_9'
MODEL_URL = 'https://data.argosopentech.com/argospm/v1/translate-bg_en-1_9.argosmodel'
MODEL_SHA256 = 'a9fd00e8d67fbe6dd9cf07012a284d51916f2d0480a4bfe8add9ba7fd4375055'
CYRILLIC = re.compile(r'[\u0400-\u04ff]')
# Remaining untranslated names/acronyms use Latin spelling, never invented English words.
LETTERS = dict(zip('абвгдежзийклмнопрстуфхцчшщъьюя',
                   ['a','b','v','g','d','e','zh','z','i','y','k','l','m','n','o','p','r','s','t','u','f','h','ts','ch','sh','sht','a','y','yu','ya']))
LETTERS.update({key.upper(): value.capitalize() for key, value in list(LETTERS.items())})
LETTERS.update({'ѝ':'i', 'Ѝ':'I', 'ё':'yo', 'Ё':'Yo', 'ы':'y', 'Ы':'Y', 'э':'e', 'Э':'E', 'щ':'sht', 'ь':'y'})


def latin_spelling(text):
    return ''.join(LETTERS.get(char, char) for char in text)


def prepare_model(folder=None):
    folder = folder or ROOT / 'data/translation-model'
    model = folder / MODEL_NAME
    if (model/'model/model.bin').exists() and (model/'sentencepiece.model').exists():
        return model
    import truststore
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder/'download.argosmodel'
    try:
        print('Downloading the Bulgarian-English model once; translation stays local.', flush=True)
        with urllib.request.urlopen(MODEL_URL, context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), timeout=60) as response, archive.open('wb') as target:
            shutil.copyfileobj(response, target)
        with archive.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != MODEL_SHA256:
                raise ValueError('The translation model checksum does not match.')
        with zipfile.ZipFile(archive) as package:
            for item in package.infolist():
                relative = Path(item.filename)
                if relative.is_absolute() or '..' in relative.parts:
                    raise ValueError('Invalid path in model archive.')
                if item.is_dir() or relative.parts[0] != MODEL_NAME:
                    continue
                # Sentence splitting below does not need the additional Stanza runtime.
                if 'stanza' not in relative.parts:
                    package.extract(item, folder)
        return model
    finally:
        archive.unlink(missing_ok=True)


class LocalTranslator:
    version = 'argos-bg-en-1.9-chunks-v2'

    def __init__(self, folder=None, names=()):
        import ctranslate2
        import sentencepiece
        model = prepare_model(folder)
        self.tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(model/'sentencepiece.model'))
        self.model = ctranslate2.Translator(str(model/'model'), device='cpu', compute_type='int8', intra_threads=4)
        self.transliterated_fragments = 0
        self.names = {part.strip() for name in names for part in self.split(name)}

    def split(self, text):
        # Keep paragraph and sentence separators. Long sentences are split at word boundaries.
        pieces = re.split(r'(\n+|(?<=[.!?])\s+(?=[A-ZА-Я]))', text)
        result = []
        for piece in pieces:
            if len(self.tokenizer.encode(piece)) <= 240:
                result.append(piece)
                continue
            words = re.findall(r'\S+\s*|\s+', piece)
            chunk = ''
            for word in words:
                if len(self.tokenizer.encode(word)) > 240:
                    raise ValueError('A single text token exceeds the translation limit.')
                if chunk and len(self.tokenizer.encode(chunk + word)) > 240:
                    result.append(chunk)
                    chunk = ''
                chunk += word
            if chunk:
                result.append(chunk)
        return result

    def translate_many(self, texts):
        fragments = [self.split(text) for text in texts]
        unique = list(dict.fromkeys(part.strip() for parts in fragments for part in parts if CYRILLIC.search(part)))
        translated = {}
        for offset in range(0, len(unique), 32):
            batch = unique[offset:offset+32]
            results = self.model.translate_batch(
                [self.tokenizer.encode(text, out_type=str) for text in batch],
                beam_size=4, max_input_length=0, max_decoding_length=1024,
                replace_unknowns=True, length_penalty=1.0)
            for original, result in zip(batch, results):
                tokens = result.hypotheses[0]
                if len(tokens) >= 1024 or not ''.join(tokens).replace('▁', ' ').strip():
                    # Occasionally the model repeats a phrase; retry with a repetition limit.
                    retry = self.model.translate_batch(
                        [self.tokenizer.encode(original, out_type=str)], beam_size=4,
                        max_input_length=0, max_decoding_length=1024, replace_unknowns=True,
                        no_repeat_ngram_size=4, length_penalty=1.0)[0]
                    tokens = retry.hypotheses[0]
                if len(tokens) >= 1024:
                    raise ValueError('Translation reached its output limit; refusing truncated text.')
                # Decode model pieces directly; its output vocabulary includes English-only tokens.
                value = ''.join(tokens).replace('▁', ' ').strip()
                if not value and original in self.names:
                    self.transliterated_fragments += 1
                    value = latin_spelling(original)
                if not value:
                    raise ValueError('The translation model returned empty text.')
                if CYRILLIC.search(value):
                    self.transliterated_fragments += 1
                    value = latin_spelling(value)
                if CYRILLIC.search(value):
                    raise ValueError('Unsupported Cyrillic characters remain after translation.')
                translated[original] = value
        output = []
        for parts in fragments:
            converted = []
            for part in parts:
                if part.strip() in translated:
                    prefix = part[:len(part)-len(part.lstrip())]
                    suffix = part[len(part.rstrip()):]
                    converted.append(prefix + translated[part.strip()] + suffix)
                else:
                    converted.append(part)
            output.append(''.join(converted))
        return output
