# M4a notes (in progress)

The milestone note for M4a (sandbox). It is completed when M4a closes; until then it holds the measurements the contract
asks packages to record.

## Measurements

| What | Value | How | Contract |
|---|---|---|---|
| Disk watcher's walk at `DSA_SANDBOX_WORK_QUOTA_FILES` (default 1,000,000 entries) | 39.45 s for 1,000,001 entries | S2 container, `tests/sandboxd/test_disk.py::test_the_real_walk_time_at_the_default_file_quota_is_recorded` (before its `DSA_S2_WALK_TIME` opt-in existed, so it ran unconditionally) with `--tmpfs /work:uid=10001,gid=10001,nr_inodes=2m`, 2026-11-10, wave 1's tree after its second fix wave | M4a §3.4, M4-1 row, Revision 11 |

The walk runs in a worker thread and never blocks the event loop, but one pass over a project at its full entry quota
takes about 40 s on tmpfs, so watcher passes are that far apart while such a project exists. Open for the M4a close:
whether the default entry quota should be lower (a review item for M4-12 and A10, not changed here).

## Egress: base pin and DNS rebinding (M4-4, Revision 12)

Egress base pin (read 2026-11-09 by a research agent, live): `ubuntu/squid:6.6-24.04_edge`, index digest
`sha256:8a3baed477e2c282ab8aa5edad442f69873246964f225c5c2ae8364b6610963c` (a manifest list of four architectures), pushed
2026-05-07T21:56:47Z per `hub.docker.com/v2/repositories/ubuntu/squid/tags/6.6-24.04_edge` and the registry's
`Docker-Content-Digest`; older than 14 days. The only newer tag, `7.2-26.04_edge`, was pushed 2026-11-07 and is too new.
The build ran `apt-get full-upgrade` on 2026-05-05, when noble shipped squid `6.14-0ubuntu0.24.04.2` (Launchpad), so the
image most likely holds Squid 6.14, not the 6.6 its tag names. That is inferred: `squid -v` in the pinned image must
confirm it when the lead first builds egress. The image predates noble's later squid security updates of 2026-06-16 and
2026-10-20.

**Rebinding: one resolution is not guaranteed.** From Squid's source at tag `SQUID_6_14` (commit `a8c54a8`):
- The `dst` ACL (`src/acl/DestinationIp.cc`, `ACLDestinationIP::match`) and peer selection (`src/peer_select.cc`,
  `PeerSelector::resolveSelected`) each look the host up in the ipcache by name.
- They share one answer only while that cache entry is unexpired. `src/ipcache.cc` re-queries an expired entry and clamps
  an entry's lifetime to `[negative_dns_ttl, positive_dns_ttl]`.
- An entry that expires or is evicted between the check and the connect gives a second answer that was never checked.
- A lookup that fails at check time makes the ACL match nothing, so `to_blocked` does not deny that request.
- No Squid 6.14 directive prevents this: `dns_v4_first` is obsolete, and `host_verify_strict` does not check resolved
  addresses.

**Lead's ruling.** Egress stays cut (compose profile `egress`) for M4. Before it is ever enabled, the window must be closed
outside Squid. Two options: a resolver that refuses private answers for public names, such as Unbound's
`private-address:`, which its manual describes as rebinding protection; or a firewall inside the egress container that
drops its outbound traffic to the `to_blocked` ranges and so checks the address actually connected to. Either one is a
contract change made when egress is first needed (IMPLEMENTATION_PLAN). A7's rebinding row stays the pass condition, and
against today's configuration it would fail in principle.

## Fixtures recorded by the lead

- `tests/kernel_agent/late_modules.v1.json`: the late-import list of the S2 test image's kernel (169 top-level modules),
  from the failure message of `test_a_module_planted_in_work_for_each_late_import_is_not_loaded` (Revision 11). A new
  late import shows as a diff of this file.
