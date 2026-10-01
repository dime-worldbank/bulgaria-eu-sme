"""A deterministic stand-in for the authorised GetActualStateV3 adapter."""

import hashlib
from typing import Protocol

from .runtime import RegistryError

OPERATION = 'TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI.GetActualStateV3'
DOCUMENTATION = 'https://info-regix.egov.bg/public/administrations/AV/registries/operations/TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI/GetActualStateV3'
GENERATOR_VERSION = 'commercial-synthetic-v1'
FIELDS = ('00010', '00020', '00030', '00050', '00061', '00310')


def request_payload(identifier):
    # These are the documented operation fields, not a guessed SOAP envelope.
    return {'UIC': identifier, 'FieldList': ','.join(FIELDS)}


class ProfileSource(Protocol):
    # A future transport must decode the XML into this selected business profile.
    def fetch(self, identifier: str) -> dict: ...


class SyntheticSource:
    def __init__(self, seed=2023):
        self.seed = seed

    def fetch(self, identifier):
        number = int(hashlib.sha256(f'{self.seed}:{identifier}'.encode()).hexdigest()[:12], 16)
        cities = ('Sofia', 'Plovdiv', 'Varna', 'Burgas', 'Ruse')
        city = cities[number % len(cities)]
        # Every value below is fictional, even when the join identifier is real.
        return {'registry_identifier': identifier,
                'registered_name': f'SYNTHETIC organisation {number % 1000000:06d}',
                'legal_form': ('EOOD', 'OOD', 'EAD')[number % 3],
                'economic_activity_code': ('62.01', '25.11', '41.20', '10.71')[number % 4],
                'registered_municipality': city,
                'registered_address': f'SYNTHETIC address {number % 100 + 1}, {city}, Bulgaria',
                # This is a fictional amount and currency, not an assumption about live RegiX data.
                'capital_amount': f'{(number % 1000 + 1) * 100}.00',
                'capital_currency': 'EUR'}


class LiveSource:
    def __init__(self):
        raise RegistryError('Live RegiX access is not configured. Credentials, the authorised gateway contract and XML field mapping must be verified first. Use --mode synthetic for test data.')
