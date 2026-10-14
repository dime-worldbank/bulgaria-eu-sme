"""Project links for every organisation listed in UMIS."""

# UNION keeps each entity-project pair once, even across several roles or contracts.
ALL_PROJECT_LINKS_SQL = """
    SELECT beneficiary_entity_id AS entity_id, project_id
    FROM projects
    WHERE beneficiary_entity_id IS NOT NULL

    UNION

    SELECT json_extract(partner.value, '$.entityId'), project.project_id
    FROM projects AS project, json_each(project.partners) AS partner
    WHERE json_extract(partner.value, '$.entityId') IS NOT NULL

    UNION

    SELECT entity_id, project_id
    FROM contract_records
    WHERE entity_id IS NOT NULL AND project_id IS NOT NULL

    UNION

    SELECT json_extract(subcontractor.value, '$.entityId'), contract.project_id
    FROM contract_records AS contract,
         json_each(contract.subcontract_entities) AS subcontractor
    WHERE contract.project_id IS NOT NULL
      AND json_extract(subcontractor.value, '$.entityId') IS NOT NULL
"""

# Keep unknown status; exclude only entities officially classified as Public.
PROJECT_LINKS_SQL = f"""
    SELECT link.entity_id, link.project_id
    FROM ({ALL_PROJECT_LINKS_SQL}) AS link
    JOIN entities AS entity ON entity.entity_id = link.entity_id
    WHERE COALESCE(entity.company_legal_status, '') <> 'Public'
"""
