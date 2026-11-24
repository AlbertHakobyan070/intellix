"""The renderer's package (docs/contracts/M5a.md 8.3; Revision 17, M5-5 ruling 11).

Contract: this module re-exports `render/verify.py`'s names only. It imports neither `render/markup.py`, `render/pdf.py` nor
any render library, so a critic import (M5-4) never loads xhtml2pdf, reportlab or Pillow, nor sets reportlab's invariant.
Callers of the renderers import `ds_agents.render.markup` and `ds_agents.render.pdf` by name."""
from __future__ import annotations

from ds_agents.render.verify import ANCHOR, ReportVerify, TapClaim, TapSource, verify_payload

__all__ = ["ANCHOR", "ReportVerify", "TapClaim", "TapSource", "verify_payload"]
