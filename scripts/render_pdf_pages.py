#!/usr/bin/env python3
"""Render PDF pages to PNG for the Vision OCR adapter (isolated pymupdf env)."""
import argparse
import os
import fitz

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf"); ap.add_argument("outdir"); ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--max-pages", type=int, default=0)
    args = ap.parse_args()
    os.makedirs(args.outdir, exist_ok=True)
    doc = fitz.open(args.pdf)
    count = 0
    for i, page in enumerate(doc):
        if args.max_pages and i >= args.max_pages:
            break
        pix = page.get_pixmap(dpi=args.dpi)
        pix.save(os.path.join(args.outdir, "page-%04d.png" % (i + 1)))
        count += 1
    print("pages=%d" % count)

if __name__ == "__main__":
    main()
