# Credits and licences

The full list of credits is in [CREDITS.md](../CREDITS.md). This page keeps the lines to copy into the
project report and keeps the open question of the code's own licence.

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

## 2. The licence of our own code: not decided yet

MediCue is a graduation project, and on 31 December 2026 the team decided to choose a licence later. Decide it
before anybody sells MediCue, or before people outside the team use it or its code.

What to know for that decision:

- The training code and starting weights of our pill counter come from Ultralytics YOLO, under AGPL-3.0.
  Ultralytics says that models trained with them are AGPL-3.0 as well.
- Each person who wrote code owns the copyright of their part, so everybody must agree. This includes the
  chatbot and the app.

| Choice | What to do | Cost |
|---|---|---|
| AGPL-3.0 | Add its text as `LICENSE` to both repositories. Everybody may then use the code, but must share their changes | Free |
| A freer licence, such as MIT | Train the pill counter again with a detector that is not AGPL, without the Medical Pills dataset, and measure it again | Days of work; accuracy may change |
| Closed source | Buy an Ultralytics Enterprise licence | Paid |

This is a summary for the team, not legal advice.
