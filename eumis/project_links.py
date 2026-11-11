"""Who takes part in each project, in which role, and whether they are in scope.

UMIS lists four kinds of participant: the project beneficiary, project partners,
contract holders (contractors) and their subcontractors. It does not say whether a
contractor receives support or only delivers a service, so the scope is derived
from whose project it is:

- public_entity:   the organisation itself is officially Public in UMIS.
- intermediary:    a contractor of a financial-instrument project. The money passes
                   through it to final recipients, who are not published in UMIS.
- public_supplier: a contractor of any other project whose beneficiary is Public,
                   e.g. IT, cleaning, telecoms or event services bought by an agency.
- recipient:       everyone else, including the contractors of private beneficiaries.

Only recipient links are in scope for the entity-level analysis.
"""

# Projects that pay programme money into financial instruments. Their contractors
# are the fund managers and banks selected by the Fund of Funds (FMFIB), not
# supported firms. Review this list when new financial-instrument projects appear.
FINANCIAL_INSTRUMENT_PROJECTS = ('BG16RFPR001-1.005-0001',)

# Each source row is tagged with the role the organisation plays in the project.
ROLE_LINKS_SQL = """
    SELECT beneficiary_entity_id AS entity_id, project_id, 'beneficiary' AS role
    FROM projects
    WHERE beneficiary_entity_id IS NOT NULL

    UNION ALL

    SELECT json_extract(partner.value, '$.entityId'), project.project_id, 'partner'
    FROM projects AS project, json_each(project.partners) AS partner
    WHERE json_extract(partner.value, '$.entityId') IS NOT NULL

    UNION ALL

    SELECT entity_id, project_id, 'contractor'
    FROM contract_records
    WHERE entity_id IS NOT NULL AND project_id IS NOT NULL

    UNION ALL

    SELECT json_extract(subcontractor.value, '$.entityId'), contract.project_id, 'subcontractor'
    FROM contract_records AS contract,
         json_each(contract.subcontract_entities) AS subcontractor
    WHERE contract.project_id IS NOT NULL
      AND json_extract(subcontractor.value, '$.entityId') IS NOT NULL
"""

_FI_LIST = ', '.join(f"'{project}'" for project in FINANCIAL_INSTRUMENT_PROJECTS)

# One row per entity-project pair, even across several roles or contracts.
PARTICIPANTS_SQL = f"""
    WITH pairs AS (
        SELECT entity_id, project_id,
               max(role = 'beneficiary') AS is_beneficiary,
               max(role = 'partner') AS is_partner,
               max(role = 'contractor') AS is_contractor,
               max(role = 'subcontractor') AS is_subcontractor
        FROM ({ROLE_LINKS_SQL})
        GROUP BY entity_id, project_id
    )
    SELECT pair.entity_id, pair.project_id,
           pair.is_beneficiary, pair.is_partner, pair.is_contractor, pair.is_subcontractor,
           -- A fixed order gives stable labels such as 'Beneficiary, Contractor'.
           -- Built with || rather than concat_ws, which needs SQLite 3.44.
           ltrim(CASE WHEN pair.is_beneficiary THEN ', Beneficiary' ELSE '' END
                 || CASE WHEN pair.is_partner THEN ', Partner' ELSE '' END
                 || CASE WHEN pair.is_contractor THEN ', Contractor' ELSE '' END
                 || CASE WHEN pair.is_subcontractor THEN ', Subcontractor' ELSE '' END, ', ') AS roles,
           CASE
               WHEN entity.company_legal_status = 'Public' THEN 'public_entity'
               -- Only delivery roles are reclassified; a partner keeps its recipient status.
               WHEN NOT (pair.is_beneficiary OR pair.is_partner)
                    AND pair.project_id IN ({_FI_LIST}) THEN 'intermediary'
               WHEN NOT (pair.is_beneficiary OR pair.is_partner)
                    AND beneficiary.company_legal_status = 'Public' THEN 'public_supplier'
               ELSE 'recipient'
           END AS link_type
    FROM pairs AS pair
    JOIN entities AS entity ON entity.entity_id = pair.entity_id
    JOIN projects AS project ON project.project_id = pair.project_id
    LEFT JOIN entities AS beneficiary ON beneficiary.entity_id = project.beneficiary_entity_id
"""

# The in-scope bridge for Power BI and the employment population.
ENTITY_PROJECTS_SQL = """
    SELECT entity_id, project_id, is_beneficiary, is_partner, is_contractor, is_subcontractor, roles
    FROM project_participants
    WHERE link_type = 'recipient'
"""


def create_views(db):
    """(Re)create the participant views; they read the UMIS tables and store nothing."""
    db.execute('DROP VIEW IF EXISTS entity_projects')
    db.execute('DROP VIEW IF EXISTS project_participants')
    db.execute(f'CREATE VIEW project_participants AS {PARTICIPANTS_SQL}')
    db.execute(f'CREATE VIEW entity_projects AS {ENTITY_PROJECTS_SQL}')
