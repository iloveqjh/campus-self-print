"""Generate the three-page, non-sensitive A4 demonstration fixture."""
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4

root = Path(__file__).resolve().parents[1]
target = root / 'samples' / 'demo-3-pages.pdf'
target.parent.mkdir(parents=True, exist_ok=True)
c = canvas.Canvas(str(target), pagesize=A4)
c.setTitle('Campus Print - 3 page demonstration')
titles = ['Your next idea, on paper.', 'Three pages. Two copies.', 'Check the complete journey.']
descriptions = [
    ['A small document for a complete printing journey.', 'Upload this file, choose your settings, and preview the result.', 'This sample contains no personal information.'],
    ['Choose all 3 pages, 2 copies and double-sided printing.', 'Expected printed sides: 6. Expected sheets: 4.', 'Each copy starts on a new sheet.'],
    ['Preview, price and printer use the same final PDF.', 'Demo payment does not collect money.', 'The simulated device never sends anything to a real printer.']
]
for page in range(3):
    c.setFillColor(HexColor('#F8F6FC'))
    c.rect(0, 0, A4[0], A4[1], fill=1, stroke=0)
    c.setFillColor(HexColor('#39205F'))
    c.rect(0, A4[1] - 17, A4[0], 17, fill=1, stroke=0)
    c.setFont('Helvetica-Bold', 12)
    c.drawString(54, 752, 'CAMPUS PRINT / DEMONSTRATION')
    c.setFont('Helvetica-Bold', 28)
    c.drawString(54, 652, titles[page])
    c.setFillColor(HexColor('#8050C8'))
    c.setFont('Helvetica-Bold', 100)
    c.drawString(54, 490, f'0{page + 1}')
    c.setFillColor(HexColor('#50475E'))
    c.setFont('Helvetica', 12)
    for index, line in enumerate(descriptions[page]):
        c.drawString(54, 418 - index * 25, line)
    c.setStrokeColor(HexColor('#DDD3EC'))
    c.line(54, 105, A4[0] - 54, 105)
    c.setFont('Helvetica', 10)
    c.drawString(54, 80, 'A4 / Black and white / PDF')
    c.drawRightString(A4[0] - 54, 80, f'{page + 1} / 3')
    c.showPage()
c.save()
print(target)
