"""Constrained configuration experiment using the existing source-bound assembler."""
from accounting.local_statement import extract_local_statement
from accounting.statement_guidance import bind_compact, compact_messages, compact_packet
from accounting.statement_hints import read_evidence
from accounting.statement_recipes import bind_recipe, make_recipe


def configuration(pdf, response=None, recipe=None):
    evidence = read_evidence(pdf.path)
    if recipe is not None:
        hints = bind_recipe(evidence, recipe)
        return {'candidate': extract_local_statement(pdf.path, strategy='pymupdf', hints=hints)}
    packet, contract = compact_packet(evidence, include_documents=False)
    if response is not None:
        classified = contract.model_validate(response).model_dump()
        hints = bind_compact({**evidence, 'summaries': []}, packet, classified)
        recipe = make_recipe(evidence, hints)
        return {'candidate': extract_local_statement(pdf.path, strategy='pymupdf', hints=hints),
                'recipe': recipe}
    crops = []
    for payload in packet['layouts'].values():
        header = next(h for h in evidence['headers'] if h['region_id'] == payload['bindings']['region_id'])
        page = evidence['pages'][header['page'] - 1]
        ids = set(header['header_ids'] + header['example_ids'])
        words = [w for w in page['words'] if w['id'] in ids]
        bbox = [0, max(0, min(w['top'] for w in words) - 8), page['width'],
                min(page['height'], max(w['bottom'] for w in words) + 8)]
        crops.append(pdf.render(header['page'], bbox=bbox, grid=False))
    return {'messages': compact_messages(packet), 'schema': contract.model_json_schema(),
            'crops': crops, 'layout_count': len(packet['layouts']),
            'source_sha256': evidence['source_sha256'], 'pages_scanned': len(evidence['pages'])}
