"""A minimal PDF writer, so tests can place words at exact positions."""


def make_pdf(pages: list[list[tuple[float, float, str]]], size: int = 9) -> bytes:
    """Each page is a list of (x, y from the top, text)."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for words in pages:
        ops = "".join("BT /F1 {} Tf {} {} Td ({}) Tj ET\n".format(
            size, x, 792 - y, t.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")) for x, y, t in words)
        stream = ops.encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                    b"/Resources << /Font << /F1 3 0 R >> >> >>" % len(objs))
        kids.append(len(objs))
    objs[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), b" ".join(b"%d 0 R" % k for k in kids))
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)


COLS = {"All": 250, "Dem": 310, "Ind": 370, "Rep": 430}


def crosstab_page() -> list[tuple[float, float, str]]:
    """Q1 with a blank cell: no value for Ind in the "Oppose" row."""
    rows = [("Support", ["61%", "70%", "58%", "49%"]), ("Oppose", ["22", "15", "", "33"]),
            ("Not sure", ["17", "15", "19", "18"])]
    page = [(50, 80, "Q1. Do you support or oppose safety testing for AI models?")]
    page += [(x, 110, name) for name, x in COLS.items()]
    for i, (label, vals) in enumerate(rows):
        y = 130 + 16 * i
        page.append((50, y, label))
        page += [(x, y, v) for v, x in zip(vals, COLS.values()) if v]
    return page
