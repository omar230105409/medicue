# Credits and licences

What the project report must credit, and one licence decision the team still has to make.
Sources and full details: `computer_vision/training/sources.yaml` and the model cards in `computer_vision/models/`.

## 1. Credits for the project report

The pill-counting model in use (model 4, `computer_vision/models/pockets-yolo11n-mixed-2026-12-05.md`) was
trained on these four public datasets. Copy these lines into the report's references or acknowledgements.
CC BY 4.0 **requires** the credit; for the others it is good practice.

| Dataset | Licence | Credit line |
|---|---|---|
| RF100-VL "pill" | MIT | RF100-VL "pill" dataset, Roboflow100-VL benchmark (Robicheaux et al., 2025), https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb, MIT licence. |
| Ultralytics Medical Pills | AGPL-3.0 | Ultralytics Medical Pills dataset, https://docs.ultralytics.com/datasets/detect/medical-pills/, AGPL-3.0. |
| PHMS pill_dataset_11_08 | CC BY 4.0 | "pill_dataset_11_08" by PHMS workspace on Roboflow Universe, https://universe.roboflow.com/phms-workspace-ptgtz/pill_dataset_11_08, licensed under CC BY 4.0. |
| Can Handling (version 2) | CC BY 4.0 | "Can Handling" by Edraak Highoon Project on Roboflow Universe, https://universe.roboflow.com/edraak-highoon-project/can-handling, licensed under CC BY 4.0. |

Also credit the tools the model is built with:

- Ultralytics YOLO11 (training code and the `yolo11n.pt` starting weights), https://github.com/ultralytics/ultralytics, AGPL-3.0.
- ONNX Runtime (MIT) and OpenCV (Apache-2.0), used by the server to run the model.

Not needing credit: the other datasets in `sources.yaml` have `use: false`; they were checked and not used.

**Test photos from Wikimedia Commons.** The "photos it has never seen" results in the model cards use 32
freely licensed photos of pill strips from Wikimedia Commons. They were used only to measure the model; they
are not in the repository and were not used for training. The list of their authors and licences was not
kept. If the report **shows** any of these photos, look the photo up on commons.wikimedia.org and credit its
author and licence (usually CC BY or CC BY-SA) under it.

**IBM Plex Sans Arabic, in the app.** The PDF report is set in IBM Plex Sans Arabic, bundled at
`frontend/assets/fonts/`. It is used because the typefaces built into PDF have no Arabic letters: without
it an Arabic report prints a page of empty boxes. One family covers Arabic and Latin, so an Arabic report
and an English one look like the same document, and it is embedded in the file, so it reads the same on a
phone or a printer that has no Arabic font of its own.

Copyright 2021 IBM Corp., licensed under the **SIL Open Font Licence 1.1**, the usual licence for Google
Fonts. The OFL allows bundling in an application, including a commercial one, with no payment and no
obligation to open the app's own source. Two conditions matter here, and both are met: the full licence
travels with the fonts (`frontend/assets/fonts/OFL.txt`), and the font files are not sold on their own.
A modified font may not use the reserved name "IBM Plex"; these are unmodified.

## 2. Decision needed: the AGPL licence of the model

**Why it matters.** The Ultralytics training code and starting weights are AGPL-3.0, and so is the Medical
Pills dataset, so the trained model is covered by AGPL-3.0 too. AGPL says that if people use a program that
contains AGPL code **over a network**, they must be able to get the full source code of that program under
AGPL-3.0. Our backend runs the model for every user of the app, so this would cover the backend as well.
(The repository has no licence file today, so by default no one outside the team may reuse the code.)

**Options**

| Option | What we do | Cost |
|---|---|---|
| A. Keep the model, publish the code under AGPL-3.0 | Add a `LICENSE` file (AGPL-3.0) and make the source available to anyone who uses the running system, e.g. make the repositories public, or give the source to demo users on request. | No extra work. Anyone may reuse our code under AGPL. |
| B. Replace the model | Retrain with a detector under a permissive licence, such as YOLOX (Apache-2.0) or torchvision's detectors (BSD-3), and drop the Medical Pills dataset (only 56 of 2,459 training photos). | Days of retraining and new measurements; accuracy may change. |
| C. Buy an Ultralytics Enterprise licence | Keep everything; the licence replaces AGPL for the model. | Paid. Only worth it for a commercial product. |

**Recommendation: option A for the graduation project.** It is non-commercial, the team can publish the
code, and nothing has to be retrained. Choose option B only if MediCue is to become a closed commercial
product later. This is a summary for the team, not legal advice; check with the supervisor before the code is
published.

Until the team decides, keep `VISION_COUNTER=opencv` (no AGPL parts) on any server that people outside the
team use.
