"""The kernel agent that runs inside every kernel image (docs/contracts/M4a.md §4; M4a-D9).

Standalone and isolated: it imports only the standard library, ``jupyter_client``, ``nbformat`` and the in-image
``dsa_kernel`` helpers, never ``ds_agents`` beyond this package. ``setup`` (W0a) holds the pure ``setup_code`` function that
both the agent and sandboxd import; the agent's own modules arrive with M4-2 and are not imported here.
"""
