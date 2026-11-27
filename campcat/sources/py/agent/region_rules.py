"""How a region sits on the control it names.

Drawn from the 80 redrawn samples in `training_data` (browse them with
`campcat/sources/py/view_samples.py`). Three facts decided the text below:

* 12 of the 21 shape changes were a wide diamond redrawn as a box. Every
  diamond a human kept was within 1.12 of square; every one replaced was at
  least 1.86 times wider than tall. The model was naming the shape it meant,
  not the shape of the control.
* A redrawn region was a median 0.69 of the proposal's area: the proposal
  carries margin the control does not have.
* The proposals that stayed boxes were flush at the top and spilled on the
  right (median 17px) and left (8px).

Both agents that propose a region, and the check that adjusts one, read this
text, so they cannot disagree about what a good region is.
"""

import prompts

REGION_RULES = prompts.load("shared/region.md")

