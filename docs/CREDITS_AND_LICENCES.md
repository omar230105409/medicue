# Credits and licences

The full list of credits is in [CREDITS.md](../CREDITS.md). This page keeps the lines to copy into the
project report and explains the licence of the code.

## 1. Credits for the project report

The pill counter in use (model 4, `computer_vision/models/pockets-yolo11n-mixed-2026-12-05.md`) was trained
on these four public datasets. Copy these lines into the report's references. CC BY 4.0 **requires** the
credit; for the others it is good practice.

- RF100-VL "pill" dataset, Roboflow100-VL benchmark (Robicheaux et al., 2025), <https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb>, MIT licence.
- Ultralytics Medical Pills dataset, <https://docs.ultralytics.com/datasets/detect/medical-pills/>, AGPL-3.0.
- "pill_dataset_11_08" by PHMS workspace on Roboflow Universe, <https://universe.roboflow.com/phms-workspace-ptgtz/pill_dataset_11_08>, licensed under CC BY 4.0.
- "Can Handling" by Edraak Highoon Project on Roboflow Universe, <https://universe.roboflow.com/edraak-highoon-project/can-handling>, licensed under CC BY 4.0.
- Ultralytics YOLO11, <https://github.com/ultralytics/ultralytics>, AGPL-3.0.
- ONNX Runtime (MIT), OpenCV (Apache-2.0).

Before the report is handed in, open the two CC BY 4.0 pages in a browser and check that they still say
CC BY 4.0. Roboflow refuses automatic reading, so this was not confirmed on 31 December 2026.

The 32 test photos from Wikimedia Commons must not be shown in the report or slides without looking up each
photo's author and licence first; the list was not kept.

## 2. The licence of the code: AGPL-3.0

`LICENSE` holds the official, unchanged text of the GNU Affero General Public License v3.0.

**Why this one.** The training code and starting weights of our pill counter come from Ultralytics, which
publishes them under AGPL-3.0 and says that models trained with them are AGPL-3.0 as well. The free way to
use them is to publish the whole project under the same licence. The other way is a paid licence.

**What it means for the team**

- Anyone may use, change and share the code, also to earn money, if they keep it under AGPL-3.0.
- Anyone who uses the running system over a network must be able to get its full source code. A public
  repository with the version that is running does this. The app should link to it.
- Nobody can later close the versions that were already published. The people who wrote the code keep their
  copyright.
- It covers only what the team wrote. Libraries, datasets, the font and the logo keep their own terms.
- Each person who wrote code should agree, because each owns the copyright of their part. This includes the
  chatbot and the app. **Their agreement is not written down yet.**

**If the team decides otherwise**

| Choice | What to do | Cost |
|---|---|---|
| Keep AGPL-3.0 (now) | Nothing more to build. Write down that every member agrees, and add the same licence to the app's own repository | Free |
| A freer licence, such as MIT | Train the pill counter again with a detector that is not AGPL, without the Medical Pills dataset, and measure it again | Days of work; accuracy may change |
| Closed source | Buy an Ultralytics Enterprise licence | Paid |

This is a summary for the team, not legal advice.
