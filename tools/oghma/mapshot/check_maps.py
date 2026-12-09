#!/usr/bin/env python3
"""Do the pictures in a report match its text? Changes nothing.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/check_maps.py ZVIT_DD.MM.docx|РЕР_….docx

The invariant: right under every paragraph with an MGRS coordinate stand exactly its pictures, in
order; under a belt-planned line its belt picture (a missing one is only a note); no picture of ours
anywhere else. A coordinate that rightly has no picture (unreadable,
outside the imagery) is listed, not counted as a problem. Exit 0 = matches, 1 = does not.
Run it after ANY hand edit of a report docx; `add_maps.py` fixes a mismatch.
"""
import sys
from pathlib import Path

from docx import Document

sys.path.insert(0, str(Path(__file__).resolve().parent))
from insert_shots import audit, tags_of  # noqa: E402


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    doc = Document(sys.argv[1])
    import json
    cfg = Path(__file__).resolve().parent / "config.json"
    try:
        belts = bool(json.loads(cfg.read_text()).get("belts", True)) if cfg.exists() else True
    except ValueError:
        belts = True
    import re
    m = re.search(r"(?:ZVIT|РЕР)_(\d\d\.\d\d)", Path(sys.argv[1]).name)
    problems, notes = audit(doc, belts, m.group(1) if m else None)
    pics = sum(len(tags_of(p)) for p in doc.element.body.iterchildren(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"))
    for n in notes:
        print(f"  {n}")
    if problems:
        for p in problems:
            print(f"НЕ ЗБІГАЄТЬСЯ: {p}")
        sys.exit(1)
    print(f"знімки збігаються з текстом: {pics} на місці")


if __name__ == "__main__":
    main()
