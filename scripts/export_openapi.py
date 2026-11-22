"""Write the API contract to docs/openapi.json for the Flutter and hardware teams.

    python -m scripts.export_openapi            # writes docs/openapi.json
    python -m scripts.export_openapi out.json   # somewhere else

Import it into Postman/Insomnia or generate a Dart client from it. Re-run after API changes.
"""

import json
import sys
from pathlib import Path

from app.main import app

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "docs" / "openapi.json"


def export(path: Path = DEFAULT_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = export(Path(args[0]) if args else DEFAULT_PATH)
    print(f"OpenAPI written to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
