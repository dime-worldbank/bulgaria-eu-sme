"""A deterministic stand-in for the authorised GetActualStateV3 adapter."""

import csv
import hashlib
from pathlib import Path
from typing import Protocol

from .runtime import RegistryError
from .activity import activity_fields

OPERATION = 'TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI.GetActualStateV3'
DOCUMENTATION = 'https://info-regix.egov.bg/public/administrations/AV/registries/operations/TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI/GetActualStateV3'
GENERATOR_VERSION = 'commercial-synthetic-v2'
NACE_VERSION = 'NACE Rev. 2'
NACE_SOURCE = 'https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/nace_r2?format=TSV'
FIELDS = ('00010', '00020', '00030', '00050', '00060', '00061', '00310')


def request_payload(identifier):
    # These are the documented operation fields, not a guessed SOAP envelope.
    return {'UIC': identifier, 'FieldList': ','.join(FIELDS)}


class ProfileSource(Protocol):
    # A future transport must decode the XML into this selected business profile.
    def fetch(self, identifier: str) -> dict: ...


class SyntheticSource:
    def __init__(self, seed=2023):
        self.seed = seed
        # Keep the official code and label together. No download is needed at runtime.
        with Path(__file__).with_name('nace_rev2.csv').open(encoding='utf-8', newline='') as stream:
            self.activities = tuple((row['code'], row['description']) for row in csv.DictReader(stream))

    def fetch(self, identifier):
        number = int(hashlib.sha256(f'{self.seed}:{identifier}'.encode()).hexdigest()[:12], 16)
        cities = ('Sofia', 'Plovdiv', 'Varna', 'Burgas', 'Ruse')
        city = cities[number % len(cities)]
        # A separate hash gives each organisation a repeatable random activity.
        activity_number = int(hashlib.sha256(f'nace-rev2:{self.seed}:{identifier}'.encode()).hexdigest(), 16)
        code, _ = self.activities[activity_number % len(self.activities)]
        # The code and description are official; assigning them to this entity is fictional.
        return {'registry_identifier': identifier,
                'registered_name': f'SYNTHETIC organisation {number % 1000000:06d}',
                'legal_form': ('EOOD', 'OOD', 'EAD')[number % 3],
                'economic_activity_code': code,
                **activity_fields(code),
                'registered_municipality': city,
                'registered_address': f'SYNTHETIC address {number % 100 + 1}, {city}, Bulgaria',
                # This is a fictional amount and currency, not an assumption about live RegiX data.
                'capital_amount': f'{(number % 1000 + 1) * 100}.00',
                'capital_currency': 'EUR'}


class LiveSource:
    def __init__(self):
        raise RegistryError('Live RegiX access is not configured. Credentials, the authorised gateway contract and XML field mapping must be verified first. Use --mode synthetic for test data.')
