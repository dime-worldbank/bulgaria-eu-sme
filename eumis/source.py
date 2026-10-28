"""Download and preserve source responses before interpreting them."""

from __future__ import annotations

import gzip
import hashlib
import http.cookiejar
import json
import logging
import random
import re
import ssl
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

LOG = logging.getLogger("eumis")
MAX_BYTES = 256 * 1024 * 1024
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


# Use a clear error type when the source data cannot be safely loaded.
class DataError(ValueError):
    pass


class RequestRejected(DataError):
    """The public site returned a rejection page instead of the requested data."""


# Use UTC timestamps so logs can be compared across computers.
def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Convert data to JSON while keeping exact decimal amounts and original text.
def dumps(value) -> str:
    # Decimal values remain JSON numbers, including in nested payment arrays.
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise DataError("Non-finite number in source data")
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + dumps(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(dumps, value)) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


# Save a compressed copy of the response and a fingerprint for later checks.
def archive(body: bytes, path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wb") as output:
        output.write(body)
    return {"file": str(path.resolve()), "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}


# Handle downloads and keep a record of where each response came from.
class Client:
    # Set request limits and verify the website certificate when connecting.
    def __init__(self, directory: Path, timeout: float = 60, attempts: int = 3, ca_file: str | None = None):
        self.directory = directory
        self.timeout = timeout
        self.attempts = attempts
        self.receipts = []
        self.ca_file = ca_file
        self.tls_mode = "not_used"
        self._opener = None

    # Set up certificates only for live requests; saved files need no connection.
    @property
    def opener(self):
        if self._opener is None:
            if self.ca_file:
                context = ssl.create_default_context(cafile=self.ca_file)
                self.tls_mode = "custom_ca_file"
            else:
                try:
                    import truststore
                except ImportError as exc:
                    raise DataError(
                        "Live downloads need truststore. In your project environment, "
                        "run: python -m pip install -r requirements.txt"
                    ) from exc
                # Use this computer's trusted certificates, including those managed by IT.
                context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                self.tls_mode = "system_truststore"
            self._opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=context),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            )
            LOG.info("HTTPS certificate verification enabled; certificate_store=%s", self.tls_mode)
        return self._opener

    # Download one response, archive it, and retry temporary connection problems.
    def get(self, url: str, name: str, accept: str, *, referer: str | None = None) -> bytes:
        headers = {
            "Accept": accept,
            "User-Agent": "Bulgaria-EU-Funds-Research/0.1",
        }
        if referer is not None:
            headers["Referer"] = referer
        request = urllib.request.Request(url, headers=headers)
        for attempt in range(1, self.attempts + 1):
            started = time.monotonic()
            LOG.info("GET %s attempt=%s", url, attempt)
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    body = response.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        raise DataError("Response exceeds the 256 MiB limit")
                    # Record the source, timing and file fingerprint before reading the data.
                    receipt = {
                        "url": url, "retrieved_at": utc_now(), "status": response.status,
                        "content_type": response.headers.get("Content-Type"),
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                        "source_headers": {k: v for k, v in response.headers.items()
                                           if k.lower() in {"date", "etag", "last-modified", "x-generated-at", "x-total-projects", "x-total-contracts", "x-total-entities"}},
                        # Keep earlier rejected responses when a later retry succeeds.
                        **archive(body, self.directory / (name + (f".attempt-{attempt}" if attempt > 1 else "") + ".gz")),
                    }
                    receipt["attempt"] = attempt
                self.receipts.append(receipt)
                LOG.info("RESPONSE %s", dumps(receipt))
                # Some website errors arrive with a success status; check the content too.
                if b"request rejected" in body[:2048].lower():
                    support = re.search(rb"support ID is:\s*<?([0-9]+)", body[:4096], re.I)
                    reference = f" Support ID: {support.group(1).decode('ascii')}." if support else ""
                    raise RequestRejected("The site returned an HTML rejection/error page, not data; response archived."
                                          + reference)
                if b"<html" in body[:512].lower() and "text/html" not in accept:
                    raise DataError("The site returned an unexpected HTML page, not data; response archived.")
                return body
            except RequestRejected as exc:
                LOG.warning("Request rejected by the site: %s", exc)
                if attempt == self.attempts:
                    raise
                delay = 2 ** attempt
            except urllib.error.HTTPError as exc:
                LOG.warning("HTTP status=%s url=%s", exc.code, url)
                # Retry only temporary server errors or requests that were rate limited.
                if exc.code not in {429, 500, 502, 503, 504} or attempt == self.attempts:
                    raise
                retry_after = exc.headers.get("Retry-After", "")
                delay = min(float(retry_after), 60) if retry_after.isdigit() else 2 ** attempt
                exc.close()
            except (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLCertVerificationError) as exc:
                # Repeating a request cannot fix an untrusted certificate.
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                if isinstance(reason, ssl.SSLCertVerificationError):
                    raise DataError(
                        "HTTPS certificate verification failed. Check this computer's "
                        "trusted certificates with IT, especially on a company VPN or proxy. "
                        "If IT provides a CA bundle, use --ca-file /path/to/bundle.pem. "
                        "Certificate verification remains enabled."
                    ) from exc
                LOG.warning("Request failed: %s", exc)
                if attempt == self.attempts:
                    raise
                delay = 2 ** attempt
            # Wait before trying again to avoid repeatedly hitting a busy website.
            time.sleep(delay + random.uniform(0, 0.5))
        raise RuntimeError("Unreachable retry state")


# Read a saved response, including compressed files, within the size limit.
def read_file(path: Path) -> bytes:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as source:
        body = source.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise DataError("Input exceeds the 256 MiB limit")
    return body


# Read XML and reject special declarations that could expand unwanted content.
def xml_root(body: bytes):
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise DataError("DTD/entity declarations are not supported")
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise DataError(f"Invalid XML response: {exc}") from exc


# Convert XML fields into the same lists and values used for JSON input.
def xml_value(node):
    # Keep missing values separate from empty strings or zero amounts.
    if node.get(NIL) in {"true", "1"}:
        return None
    arrays = {"Projects", "Contracts", "Entities", "Partners", "SubcontractEntities", "ActuallyPaidAmounts", "PlaceOfExecution"}
    if node.tag in arrays:
        return [xml_value(child) for child in node]
    if len(node):
        return {child.tag[0].lower() + child.tag[1:]: xml_value(child) for child in node}
    if node.tag in {"TotalValue", "BeneficiaryFunding", "Amount", "Value"}:
        return Decimal(node.text) if node.text else None
    if node.tag == "DurationInMonths":
        return int(node.text) if node.text else None
    return node.text if node.text is not None else ""


# Accept JSON or XML and check the response structure before loading it.
def parse_data(body: bytes) -> dict:
    if body.lstrip().startswith(b"{"):
        data = json.loads(body, parse_float=Decimal, parse_constant=lambda s: (_ for _ in ()).throw(DataError(f"Invalid number {s}")))
    else:
        root = xml_root(body)
        if root.tag != "Container" or root.find("Projects") is None:
            raise DataError("Expected the Open Data export, not a project-search report or HTML page")
        data = xml_value(root)
        data.update(root.attrib)
        for key in ("totalProjects", "totalContracts", "totalEntities"):
            if key in data:
                data[key] = int(data[key])
    if not isinstance(data, dict):
        raise DataError("Expected an object at the response root")
    # When source totals are available, confirm that every reported row arrived.
    for collection, total in (("projects", "totalProjects"), ("contracts", "totalContracts"), ("entities", "totalEntities")):
        rows = data.get(collection)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise DataError(f"Missing or invalid {collection} array")
        if total in data and (type(data[total]) is not int or data[total] != len(rows)):
            raise DataError(f"{total} does not match the number of {collection}")
    return data
