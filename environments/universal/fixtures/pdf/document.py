"""Write a synthetic one-page document for the image's offline PDF checks."""

import sys

content = "BT /F1 14 Tf 10 40 Td (Review fixture) Tj ET\n"
objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 160 80] "
    "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    f"<< /Length {len(content)} >>\nstream\n{content}endstream",
]
pdf = "%PDF-1.4\n"
offsets = []
for number, obj in enumerate(objects, 1):
    offsets.append(len(pdf))
    pdf += f"{number} 0 obj\n{obj}\nendobj\n"
xref = len(pdf)
size = len(objects) + 1
pdf += f"xref\n0 {size}\n0000000000 65535 f \n"
pdf += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
pdf += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
sys.stdout.buffer.write(pdf.encode("ascii"))
