"""Documented RegiX fields behind a small, replaceable source interface."""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Protocol

from .runtime import RegistryError

OPERATION = 'TechnoLogica.RegiX.NRAEmploymentContractsAdapter.APIService.INRAEmploymentContractsAPI.GetEmploymentContracts'
DOCUMENTATION = 'https://info-regix.egov.bg/public/administrations/NRA/registries/operations/TechnoLogica.RegiX.NRAEmploymentContractsAdapter.APIService.INRAEmploymentContractsAPI/GetEmploymentContracts'
GENERATOR_VERSION = 'employment-synthetic-v1'


@dataclass(repr=False)
class ContractPage:
    # This is our internal adapter contract, not a claim about the SOAP envelope.
    identifier: str
    as_of_date: str
    page: int
    size: int
    records: list[dict]
    record_keys: list[str]
    last_page: bool
    report_date: str
    total_records: int | None = None
    status: str = 'ok'
    contracts_filter: str = 'Active'


def request_payload(identifier, as_of_date, page, size):
    return {'Identity': {'ID': identifier, 'TYPE': 'Bulstat'}, 'ContractsFilter': 'Active',
            'DateTo': as_of_date.isoformat(), 'Page': page, 'Size': size}


class EmploymentSource(Protocol):
    def fetch_page(self, identifier: str, as_of_date: date, page: int, size: int) -> ContractPage: ...


class SyntheticSource:
    def __init__(self, seed=2023):
        self.seed = seed

    def fetch_page(self, identifier, as_of_date, page, size):
        number = int(hashlib.sha256(f'{self.seed}:{identifier}'.encode()).hexdigest()[:12], 16)
        months = (as_of_date.year - 2023) * 12 + as_of_date.month - 1
        # Stable identities give repeatable results and modest month-to-month changes.
        employees = 0 if number % 29 == 0 else max(1, 8 + number % 50 + months // 9 + (months + number) % 7 - 3)
        contract_specs = [(person, 0) for person in range(employees)]
        contract_specs += [(person, 1) for person in range(0, employees, 17)]
        records, keys = [], []
        for person, extra in contract_specs[page * size:(page + 1) * size]:
            code = ('001', '001', '001', '002', '003', '004', '001', '019')[(number + person + extra) % 8]
            unit, hours = (('1', '8'), ('1', '4'), ('1', '7'), ('2', '40'), ('2', '20'), (None, None))[(person + number + extra) % 6]
            records.append({'ContractorBulstat': identifier,
                            'IndividualEIK': f'SYNTHETIC-PERSON-{number}-{person}',
                            'IndividualNames': 'SYNTHETIC PERSON - NEVER STORE',
                            'ContractGroundsCode': code, 'CodeHours': unit, 'WorkingHours': hours,
                            'BeginDate': '2023-01-01', 'EndDate': None})
            # Real RegiX relationship keys and amendment handling still need verification.
            keys.append(f'SYNTHETIC-RELATIONSHIP-{number}-{person}-{extra}')
        return ContractPage(identifier, as_of_date.isoformat(), page, size, records, keys,
                            (page + 1) * size >= len(contract_specs),
                            datetime.now(timezone.utc).isoformat(), len(contract_specs))


class LiveSource:
    def __init__(self):
        raise RegistryError('Live RegiX access is not enabled. First verify authorisation, the gateway and XML contract, historical coverage, pagination, relationship identity, and the privacy rules. Use --mode synthetic for test data.')
