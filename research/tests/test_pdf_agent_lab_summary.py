"""Long documents must not bury their summary under repeated account headers."""
import fitz
import pytest

from experiments.pdf_agent_lab.pdf_tools import PDFTools


def test_middle_summary_is_found_across_one_hundred_pages(tmp_path):
    path = tmp_path / 'middle.pdf'
    with fitz.open() as doc:
        for number in range(100):
            page = doc.new_page()
            page.insert_text((30, 30), 'Example Bank')
            page.insert_text((30, 50), 'Account Number: 00112233')
            page.insert_text((30, 120), '02/04/2026 Supplier invoice 10.00 990.00')
            if number == 49:
                page.insert_text((30, 200), 'Opening Balance: 1000.00')
                page.insert_text((30, 220), 'Closing Balance: 990.00')
                page.insert_text((30, 240), 'Total Debit: 10.00')
        doc.save(path)
    pdf = PDFTools(path)
    packet = pdf.summary_evidence()
    assert any(line['page'] == 50 and 'Closing Balance' in line['text'] for line in packet['lines'])
    assert not packet['truncated']
    assert len(packet['lines']) < 20
    before = pdf.render(1)['image_base64']
    after = pdf.render(1, boxes=[[25, 105, 330, 125]])['image_base64']
    assert before != after
    with pytest.raises(ValueError, match='outside'):
        pdf.render(1, boxes=[[-1, 0, 50, 50]])
    pdf.close()


def test_format_profile_ignores_transaction_vocabulary_and_summary_values(tmp_path):
    from experiments.pdf_agent_lab.registry import page_profile
    from test_pdf_agent_lab import statement
    profiles = []
    for index, narration in enumerate(('Credit deposit', 'Debit withdrawal')):
        original = tmp_path / f'original-{index}.pdf'
        changed = tmp_path / f'changed-{index}.pdf'
        statement(original, opening=1000 + index * 100000)
        with fitz.open(original) as doc:
            page = doc[0]
            page.add_redact_annot(fitz.Rect(145, 115, 300, 135))
            page.apply_redactions()
            page.insert_text((150, 130), narration)
            doc.save(changed)
        pdf = PDFTools(changed)
        profiles.append(page_profile(pdf, 1))
        pdf.close()
    assert profiles[0] == profiles[1]


def test_column_major_summary_exposes_all_values_with_word_bindings(tmp_path):
    path = tmp_path / 'column-summary.pdf'
    with fitz.open() as doc:
        page = doc.new_page(width=720, height=500)
        for x, label in [(20, 'Opening Balance'), (160, 'Debit Count'), (280, 'Credit Count'),
                         (400, 'Debits'), (500, 'Credits'), (600, 'Closing Balance')]:
            page.insert_text((x, 200), label)
        for x, value in [(20, '0.00'), (160, '106'), (280, '22'), (400, '80,718.96'),
                         (500, '102,043.00'), (600, '21,324.04')]:
            page.insert_text((x, 220), value)
        doc.save(path)
    pdf = PDFTools(path)
    try:
        packet = pdf.summary_evidence()
        words = [word for line in packet['lines'] for word in line['words']]
        assert {'0.00', '80,718.96', '102,043.00', '21,324.04'} <= {w['text'] for w in words}
        source = {word['id']: word['text'] for word in pdf.words(1)}
        assert all(source[word['id']] == word['text'] for word in words)
        assert not packet['truncated']
    finally:
        pdf.close()
