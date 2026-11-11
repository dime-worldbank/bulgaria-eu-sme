"""Build a checked SQLite snapshot, then publish it with one atomic rename."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import __version__
from .legal_status import entity_statuses
from .project_links import create_views
from .priorities import BASE, PROGRAMME_ID, PROGRAMME_NAME, PROJECT_ID, fetch_priorities, validate_mapping
from .source import Client, DataError, archive, dumps, parse_data, read_file, utc_now

LOG = logging.getLogger("eumis")
ROOT = Path(__file__).resolve().parent.parent
API_URL = f"{BASE}/api/v1.0/opendata?ProgrammeId={PROGRAMME_ID}"


def fetch_open_data(client):
    # Start a normal portal session before calling the API. The client keeps its cookies.
    client.get(f"{BASE}/en/0/0/OpenData", "session-page.html", "text/html")
    return client.get(API_URL, "opendata.json", "application/json")


# Accept text or a missing value; reject unexpected types.
def text(value, field):
    if value is not None and not isinstance(value, str):
        raise DataError(f"{field}: expected text, got {type(value).__name__}")
    return value


# Keep monetary values exact by storing decimal text in SQLite.
def money(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, str)):
        raise DataError(f"Invalid monetary value: {value!r}")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise DataError(f"Invalid monetary value: {value!r}") from exc
    if not number.is_finite():
        raise DataError("Non-finite monetary value")
    # SQLite REAL would round these through binary floating point.
    return format(number, "f")


# Check the date format and preserve the original date and time zone.
def date(value):
    if value is not None:
        text(value, "date")
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DataError(f"Invalid ISO date: {value!r}") from exc
    return value


# Store repeated items as JSON so they fit in one column without losing rows.
def nested(value, field):
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise DataError(f"{field}: expected a list of objects or null")
    return dumps(value)


# Collect organisation IDs from partner or subcontractor lists.
def entity_refs(value, field):
    nested(value, field)
    result = []
    for item in value or []:
        entity_id = text(item.get("entityId"), field + ".entityId")
        if not entity_id:
            raise DataError(f"{field}: missing entityId")
        result.append(entity_id)
    return result


# Index records by ID and stop if a project or organisation ID is duplicated.
def unique(rows, key):
    result = {}
    for row in rows:
        identifier = text(row.get(key), key)
        if not identifier or identifier in result:
            raise DataError(f"Missing or duplicate {key}: {identifier!r}")
        result[identifier] = row
    return result


# Validate the relationships and load all three tables into a new database.
def build_database(data: dict, mapping: dict, path: Path, require_priorities=False, legal_statuses=None) -> dict:
    entities = unique(data["entities"], "entityId")
    projects = unique(data["projects"], "id")
    if not projects:
        raise DataError("The programme response is empty; refusing to replace the database")
    if any(not PROJECT_ID.fullmatch(key) for key in projects):
        raise DataError("Response contains project IDs outside Competitiveness and Innovation in Enterprises 2021–2027")
    # Collect the organisations used by projects and contracts for reference checks.
    beneficiaries, partners, references = set(), set(), set()
    for project in projects.values():
        beneficiary = project.get("projectBeneficiary")
        if not isinstance(beneficiary, dict) or not beneficiary.get("entityId"):
            raise DataError(f"Project {project['id']} has no beneficiary identifier")
        beneficiaries.add(text(beneficiary["entityId"], "projectBeneficiary.entityId"))
        partners.update(entity_refs(project.get("partners"), "partners"))
    references.update(beneficiaries | partners)
    for contract in data["contracts"]:
        if contract.get("entityId") is not None:
            references.add(text(contract["entityId"], "contract.entityId"))
        references.update(entity_refs(contract.get("subcontractEntities"), "subcontractEntities"))
    # Every referenced organisation must exist in the entities table.
    missing_refs = references - entities.keys()
    if missing_refs:
        raise DataError(f"{len(missing_refs)} entity references are absent from entities; examples: {sorted(missing_refs)[:5]}")
    # Report unmapped projects and stop if complete axis coverage was requested.
    missing_axes = sorted(projects.keys() - mapping.keys())
    if missing_axes:
        LOG.warning("UNMAPPED_PRIORITY count=%s project_ids=%s", len(missing_axes), dumps(missing_axes))
        if require_priorities:
            raise DataError("Some projects have no verified priority axis")
    # Count repeated contract IDs for the log, but retain every source record.
    counts = Counter(c.get("contractId") for c in data["contracts"])
    repeated = sum(n - 1 for n in counts.values())
    LOG.info("Duplicate contract identifiers: %s additional records; all retained", repeated)
    stats = {"projects": len(projects), "entities": len(entities), "contract_records": len(data["contracts"]),
             "unmapped_priorities": len(missing_axes), "multiple_priorities": sum(len(mapping.get(p, [])) > 1 for p in projects),
             "beneficiary_and_partner_entities": len(beneficiaries & partners), "repeated_contract_ids": repeated}
    statuses = entity_statuses(entities, projects, legal_statuses) if legal_statuses is not None else {}
    stats['legal_status_counts'] = dict(Counter(statuses.get(key) or 'Unknown' for key in entities))
    stats['legal_status_review_entities'] = sorted(key for key, value in statuses.items() if value is None)
    con = sqlite3.connect(path)
    try:
        con.executescript(Path(__file__).with_name("schema.sql").read_text())
        # Save the inserts together; undo them if any row fails to load.
        with con:
            # Load organisations first so project and contract links have valid targets.
            entity_fields = ("entityId", "entityUin", "entityName", "entityAddress", "entityZipCode", "entityCity", "entityMunicipality", "entityDistrict")
            con.executemany("""INSERT INTO entities (
                entity_id, entity_uin, entity_name, entity_address, entity_zip_code,
                entity_city, entity_municipality, entity_district
            ) VALUES (?,?,?,?,?,?,?,?)""", (
                tuple(text(row.get(k), k) for k in entity_fields)
                for row in entities.values()
            ))
            con.executemany('UPDATE entities SET company_legal_status=?, company_legal_status_review=? WHERE entity_id=?',
                            [(status, 'Conflicting official statuses: Private, Public' if status is None else None, entity)
                             for entity, status in statuses.items()])
            # Prepare each project in table-column order, including its verified axes.
            def project_rows():
                for key, row in projects.items():
                    months = row.get("durationInMonths")
                    if months is not None and (type(months) is not int or months < 0):
                        raise DataError(f"Invalid duration for {key}")
                    paid = row.get("actuallyPaidAmounts")
                    nested(paid, "actuallyPaidAmounts")
                    for payment in paid or []:
                        money(payment.get("value"))
                    yield (key, text(row.get("sourceofFunding"), "sourceofFunding"), date(row.get("initialDate")), date(row.get("endDate")), date(row.get("dateofDecisionforFunding")),
                           row["projectBeneficiary"]["entityId"], text(row.get("name"), "name"), money(row.get("totalValue")), money(row.get("beneficiaryFunding")),
                           nested(paid, "actuallyPaidAmounts"), months, text(row.get("description"), "description"), text(row.get("status"), "status"),
                           nested(row.get("partners"), "partners"), nested(row.get("placeOfExecution"), "placeOfExecution"),
                           dumps(sorted(set(mapping[key]))) if key in mapping else None)
            con.executemany("INSERT INTO projects VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", project_rows())
            # Give each contract record its own row number, even when IDs repeat.
            def contract_rows():
                for position, row in enumerate(data["contracts"], start=1):
                    contract_id = text(row.get("contractId"), "contractId")
                    if not contract_id:
                        raise DataError("Contract has no source identifier")
                    # Match the project prefix; parentheses also occur inside contract numbers.
                    project_id = contract_id.split("(", 1)[0]
                    if project_id not in projects:
                        raise DataError(f"Contract does not match a project: {contract_id!r}")
                    yield (position, contract_id, project_id, text(row.get("entityType"), "entityType"), row.get("entityId"), date(row.get("signatureDate")),
                           date(row.get("initialDate")), date(row.get("endDate")), text(row.get("description"), "description"), money(row.get("amount")),
                           nested(row.get("subcontractEntities"), "subcontractEntities"))
            con.executemany("INSERT INTO contract_records VALUES (?,?,?,?,?,?,?,?,?,?,?)", contract_rows())
            # Participant roles and scope are views over the tables above.
            create_views(con)
        # Check the saved relationships, database integrity and final row counts.
        if con.execute("PRAGMA foreign_key_check").fetchall():
            raise DataError("SQLite foreign-key validation failed")
        if con.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise DataError("SQLite integrity check failed")
        for table in ("entities", "projects", "contract_records"):
            actual = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            if actual != stats[table]:
                raise DataError(f"Stored row count differs for {table}")
        # Give SQLite table statistics to help it choose efficient queries.
        con.execute("ANALYZE")
        con.commit()
        return stats
    finally:
        con.close()


@contextmanager
# Allow only one pipeline run to write to this output folder at a time.
def output_lock(path: Path):
    # Both systems release the lock on exit, including a crash. The file stays.
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            # Windows locks a byte in the file, so ensure there is one to lock.
            if os.fstat(lock.fileno()).st_size == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            acquire = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(lock, fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise DataError("Another run is already writing this output directory") from exc
            raise
        try:
            yield
        finally:
            release()


# Prepare the output folder and hold its lock until the run finishes.
def run(args) -> Path:
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with output_lock(output / ".pipeline.lock"):
        return run_locked(args, output)


# Run extraction, transformation and loading, with a separate log for this run.
def run_locked(args, output: Path) -> Path:
    started = time.monotonic()
    # Give each run its own folder so earlier logs and raw responses remain available.
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    directory = output / "runs" / run_id
    directory.mkdir(parents=True)
    handler = logging.FileHandler(directory / "pipeline.log", encoding="utf-8")
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s")
    # Write log times in UTC; the run-folder name uses local time.
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    client = Client(directory / "raw", args.timeout, args.attempts, args.ca_file)
    # Keep extraction details in a JSON file rather than a fourth database table.
    manifest = {"run_id": run_id, "started_at": utc_now(), "programme_id": PROGRAMME_ID, "programme_name": PROGRAMME_NAME,
                "pipeline_version": __version__, "python_version": sys.version.split()[0], "sqlite_version": sqlite3.sqlite_version,
                "request_url": API_URL, "status": "running"}
    temporary = None
    try:
        LOG.info("START %s", dumps(manifest))
        # Use a saved response when supplied; otherwise download fresh data.
        if args.input:
            body = read_file(args.input)
            receipt = {"mode": "local", "input_file": str(args.input.resolve()), "source_url": args.source_url,
                       "imported_at": utc_now(), **archive(body, directory / "raw" / "opendata.gz")}
            client.receipts.append(receipt)
            LOG.info("INPUT %s", dumps(receipt))
        else:
            body = fetch_open_data(client)
        data = parse_data(body)
        manifest["source_metadata"] = {k: v for k, v in data.items() if k not in {"projects", "contracts", "entities"}}
        LOG.info("SOURCE_METADATA %s", dumps(manifest["source_metadata"]))
        # Count explicit missing values to help reviewers assess source completeness.
        manifest["null_counts"] = {name: dict(Counter(k for row in data[name] for k, value in row.items() if value is None)) for name in ("projects", "contracts", "entities")}
        LOG.info("NULL_COUNTS %s", dumps(manifest["null_counts"]))
        if args.input is None and any(k not in data for k in ("generatedAt", "totalProjects", "totalContracts", "totalEntities")):
            raise DataError("Live API response is missing generation/count metadata")
        # Use a saved axis lookup or build a fresh one from the portal.
        if args.priority_map:
            raw_mapping = read_file(args.priority_map)
            mapping_document = json.loads(raw_mapping)
            client.receipts.append({"mode": "local_priority_map", "input_file": str(args.priority_map.resolve()), **archive(raw_mapping, directory / "raw" / "priority-map.json.gz")})
            LOG.warning("Using supplied priority mapping; source provenance: %s", mapping_document.get("source_url"))
        else:
            mapping_document = fetch_priorities(client)
        mapping = validate_mapping(mapping_document)
        if 'beneficiary_legal_status' not in mapping_document:
            raise DataError('Priority mapping predates official legal status; download fresh UMIS exports')
        (directory / "priority-map.json").write_text(dumps(mapping_document), encoding="utf-8")
        manifest["priority_mapping_sha256"] = hashlib.sha256(dumps(mapping_document).encode()).hexdigest()
        # Build a separate file so an incomplete run cannot overwrite the current database.
        fd, name = tempfile.mkstemp(prefix=".regions-", suffix=".sqlite", dir=output)
        os.close(fd)
        temporary = Path(name)
        manifest["counts"] = build_database(data, mapping, temporary, args.require_priorities, mapping_document.get("beneficiary_legal_status"))
        # Record a fingerprint of the checked database for later verification.
        with temporary.open("rb") as database_file:
            manifest["database_sha256"] = hashlib.file_digest(database_file, "sha256").hexdigest()
        manifest["database"] = str(output / "regions.sqlite")
        manifest["status"] = "validated"
        # Persist the receipt before publishing so a crash cannot orphan a database.
        manifest["requests"] = client.receipts
        (directory / "manifest.json").write_text(dumps(manifest), encoding="utf-8")
        # Replace the current database only after the new file passes all checks.
        os.replace(temporary, output / "regions.sqlite")
        temporary = None
        manifest["status"] = "success"
        LOG.info("SUCCESS database=%s counts=%s sha256=%s", manifest["database"], dumps(manifest["counts"]), manifest["database_sha256"])
        return output / "regions.sqlite"
    # Record the reason for failure so it can be found in this run's log.
    except Exception as exc:
        manifest["status"] = "failed"
        manifest["error"] = {"type": type(exc).__name__, "message": str(exc)}
        LOG.exception("FAILED; the previous database has not been replaced")
        raise
    finally:
        # Remove any unfinished database and save the final run details.
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        manifest.update({"finished_at": utc_now(), "elapsed_seconds": round(time.monotonic() - started, 3), "requests": client.receipts,
                         "certificate_store": client.tls_mode})
        (directory / "manifest.json").write_text(dumps(manifest), encoding="utf-8")
        LOG.info("FINISH status=%s seconds=%s", manifest["status"], manifest["elapsed_seconds"])
        LOG.removeHandler(handler)
        handler.close()


# Read command options, start the run and report success or failure.
def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the Competitiveness and Innovation in Enterprises 2021–2027 SQLite dataset.")
    parser.add_argument("--output", type=Path, default=ROOT / "data")
    parser.add_argument("--input", type=Path, help="Replay a saved Open Data JSON/XML response (.gz accepted)")
    parser.add_argument("--source-url", help="Provenance URL for a manually downloaded input")
    parser.add_argument("--priority-map", type=Path, help="Use a saved verified project-to-axis mapping")
    parser.add_argument("--require-priorities", action="store_true", help="Fail instead of publishing projects with unmapped axes")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--ca-file", help="Trusted CA bundle, if your network requires one; TLS verification stays enabled")
    args = parser.parse_args(argv)
    # Reject invalid settings before starting the extraction.
    if args.timeout <= 0 or not 1 <= args.attempts <= 5:
        parser.error("timeout must be positive and attempts must be between 1 and 5")
    if args.input and not args.source_url:
        parser.error("--input requires --source-url so the original source is recorded")
    # Show progress in the terminal as well as saving it in the run log.
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    LOG.addHandler(console)
    try:
        path = run(args)
        print(f"Database ready: {path}")
        # A zero exit code tells the terminal that the run succeeded.
        return 0
    except (DataError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"Pipeline failed: {exc}", file=sys.stderr)
        return 1
    finally:
        LOG.removeHandler(console)
