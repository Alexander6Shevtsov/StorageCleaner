# Final release audit — privacy and exported reports

Baseline: `54a53159a21ef37eee611f35c0ba9bd8016b12f4`. Part of #12 and #18.

## Confirmed local privacy finding

Exported JSON and Markdown reports contain file and archive-entry names, hashes, issue messages and sometimes paths or volume identifiers. The original exclusive staging file used the default creation permissions (0666 restricted by umask). On a POSIX filesystem with umask 022 the resulting report could have mode 0644 after exclusive publication; a private staging directory did not make the final file private.

The new exclusive file opener requests mode 0600 before any bytes are written. The staging directory, exclusive publication, existing-file refusal, error propagation and report serialization remain unchanged. The test checks both formats with a permissive umask, then restores the previous process umask. The existing failure-injection test now patches the actual opener. No changes to existing exported files, directory permissions, journal data or recovery behavior.

This is a POSIX-mode privacy improvement, not encryption or a guarantee against inherited ACLs, filesystem policies, shared accounts, cloud synchronization or administrators. A user-selected location can have its own access policy. The documentation now warns about sharing report contents. Native ACL behavior on external volumes remains untested.

## Source review

Reviewed report generation, explicit export, private staging, SQLite journal opening and recovery metadata, application settings setup and application resources. Journal creation requests 0700 for its directory and 0600 for the database and lock; journal opening checks ownership, regular-file identity, links, mode and directory ACLs. Journal entries contain original paths and metadata required for recovery. No change to retention or encryption without a separate design and recovery assessment.

The earlier source screening did not identify a direct application HTTP/telemetry call. This is not proof of zero runtime network traffic. QtNetwork is present in the historical packaged inventory; runtime traffic observation and final package component validation remain separate tasks.

## Upstream advisories checked on 2026-12-16

- [CVE-2026-124650](https://www.qt.io/blog/security-advisory-cve-2026-124650-qt): Qt GUI font loading, 6.12.1 affected; upstream patch available, 6.12.2 planned. [PyPI](https://pypi.org/project/PySide6-Essentials/) still lists 6.12.1 as the current release. No replacement wheel or pin change.
- [CVE-2026-95611](https://www.qt.io/blog/security-advisory-cve-2026-95611-qt): Qt SVG Gaussian blur resource consumption; vendor identifies 6.12.1 as fixed for this specific advisory.
- [CVE-2026-111497](https://www.qt.io/blog/security-advisory-cve-2026-111497-qt): Brotli in Qt Network, CVSS 9.2. Exposure depends on the library used by the deployment and processing untrusted Brotli network content. Actual bundled/runtime linkage and reachability not established for StorageCleaner. Historical inventory includes QtNetwork. Do not infer exposure or absence merely from the Qt version. Vendor recommends Brotli 1.2.1 or later.

No claim of exhaustive CVE coverage or successful native security acceptance. Public DMG remains blocked on #18 and distribution compliance.
