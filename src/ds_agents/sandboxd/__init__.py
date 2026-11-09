"""sandboxd: the only process that talks to Docker at run time (docs/contracts/M4a.md §3; CONSENSUS D17).

``contract`` holds the frozen models that sandboxd, its tests and M4b's sandbox tool import (M4a §7). The other modules
(``app``, ``docker_ops``, ``admission``, ...) arrive with M4-1 and are not imported here.
"""
