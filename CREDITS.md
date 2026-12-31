# Credits

MediCue is built with the work of other people. This page names the datasets, models, libraries and fonts
that need credit, with the licence each one states. Licences were checked on 31 December 2026 at the place
named in "Checked at". "Not confirmed" means we could not read the licence at its source on that day.

The project's own code is published under the GNU Affero General Public License v3.0 ([LICENSE](LICENSE)).
Why, and what it means, is in [docs/CREDITS_AND_LICENCES.md](docs/CREDITS_AND_LICENCES.md).

## Datasets the pill counter was trained on

| Dataset | Credit | Licence | Checked at |
|---|---|---|---|
| RF100-VL "pill" | Roboflow100-VL benchmark: Robicheaux, Popov, Madan, Robinson, Nelson, Ramanan, Peri (2025), arXiv:2505.20612. Data: <https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb>, downloaded from <https://huggingface.co/datasets/LibreYOLO/rf100-vl> | MIT | Hugging Face page and its `NOTICE` file |
| Ultralytics Medical Pills | Ultralytics, "Medical-pills Detection Dataset", version 1.0.0 (2024), <https://docs.ultralytics.com/datasets/detect/medical-pills/> | AGPL-3.0 for the collection and its labels; the page says third-party images keep their own licences | Ultralytics page |
| pill_dataset_11_08 | "pill_dataset_11_08" by PHMS workspace on Roboflow Universe, <https://universe.roboflow.com/phms-workspace-ptgtz/pill_dataset_11_08>, licensed under CC BY 4.0. Boxes renamed to our classes; near-duplicates removed | CC BY 4.0, as noted by the team when it was downloaded | **Not confirmed** on 31 December: the page refuses automatic reading. Open it by hand |
| Can Handling, version 2 | "Can Handling" by Edraak Highoon Project on Roboflow Universe, <https://universe.roboflow.com/edraak-highoon-project/can-handling>, licensed under CC BY 4.0. Boxes renamed to our classes; near-duplicates removed | CC BY 4.0, as noted by the team when it was downloaded | **Not confirmed** on 31 December, for the same reason |

CC BY 4.0: <https://creativecommons.org/licenses/by/4.0/>. The datasets themselves are not in this
repository. Other datasets that were checked but not used are listed in
`computer_vision/training/sources.yaml`.

**Test photos.** 32 pill-strip photos from Wikimedia Commons were used only to measure the model. They are
not in the repository, and the list of their authors was not kept, so none of them may be shown without
looking up its author and licence first.

## Models

| Model | Used for | Licence | Checked at |
|---|---|---|---|
| Ultralytics YOLO11 (`yolo11n.pt` starting weights and training code), <https://github.com/ultralytics/ultralytics> | Training our pill counter, `computer_vision/models/model.onnx` | AGPL-3.0; Ultralytics says models trained with it are AGPL-3.0 too | GitHub, Hugging Face and <https://www.ultralytics.com/license> |
| Llama 3.2 by Meta, through Ollama | Optional helper of the chatbot; not in this repository | Llama 3.2 Community License | Hugging Face model page |
| nomic-embed-text by Nomic AI, through Ollama | Optional helper of the chatbot; not in this repository | Apache-2.0 | Hugging Face page of version 1.5; the Ollama page names no licence |

## Medicine information

| Source | Licence | Checked at |
|---|---|---|
| openFDA drug labels, <https://open.fda.gov>, with links to DailyMed | CC0 1.0 unless noted otherwise. Not endorsed by the FDA | <https://open.fda.gov/license/> |
| `db/seed_catalog.json` (medicine names and short notes) | Sample data by the team; its sources were not written down: **not confirmed** | The file's own note |

## Main libraries

| Part | Library | Licence |
|---|---|---|
| Server | FastAPI, SQLAlchemy, Alembic, Pydantic, APScheduler, SlowAPI, PyJWT, pwdlib | MIT |
| Server | Uvicorn, Starlette, HTTPX | BSD-3-Clause |
| Server | psycopg 3 | LGPL-3.0 |
| Server | cryptography (Apache-2.0 or BSD-3-Clause), bcrypt, python-multipart, tzdata | Apache-2.0 |
| Pill counter | ONNX Runtime | MIT |
| Pill counter | OpenCV | Apache-2.0 |
| Pill counter | NumPy | BSD-3-Clause |
| Chatbot | ChromaDB, Streamlit (demo page) | Apache-2.0 |
| Chatbot | LangChain, Ollama | MIT |
| App | Flutter, and the http, intl, timezone, shared_preferences, google_sign_in, firebase_core, firebase_messaging, flutter_secure_storage, flutter_local_notifications and url_launcher packages | BSD-3-Clause |
| App | pdf, printing, flutter_timezone | Apache-2.0 |
| Bottle | Arduino core for ESP32, Arduino_JSON | LGPL-2.1 |
| Bottle | esp32-camera | Apache-2.0 |
| Tests and checks | pytest, Ruff, pre-commit, time-machine | MIT |

Checked in each library's repository or in the licence that comes with the installed package. Every library
keeps its own copyright notice; the smaller libraries these ones use are not listed.

## Font

**IBM Plex Sans Arabic**, Copyright © 2017 IBM Corp. with Reserved Font Name "Plex", SIL Open Font
License 1.1. It is used unmodified in the app's PDF report; the licence travels with it in
`frontend/assets/fonts/OFL.txt`.

## Logo and pictures

The MediCue logo and the app's pictures (`frontend/assets/images/`): who made them and under which terms
is **not confirmed** in the project files. The university's name and logo belong to the university. None of
these are covered by the code's licence.
