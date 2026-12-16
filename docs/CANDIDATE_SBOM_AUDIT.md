# Candidate DMG and SBOM audit

Baseline: `6e44dadf6061fd2eefc8f01db613f590192d3a72`. Part of #12 and #18.

The historical audited DMG and historical SBOM evidence remain unchanged. Current builds use CPython 3.14.11 and OpenSSL 3.5.10; build-runtime preflight alone does not establish exact native component versions inside a frozen executable.

## New runner acceptance step

After the existing ARM64 build and checksum verification, mount the newly built DMG read-only at a private temporary mountpoint. Verify the contained app's code signature, resource and native Mach-O checks. Compare regular-file SHA-256 and exact symlink targets against the pre-image app, without following directory symlinks. Reject missing, added or changed file entries. Empty directories, ACLs, extended attributes and filesystem metadata are not included in this content comparison. Generate a CycloneDX 1.6 SBOM from the mounted app and actual image, verify its image digest and record inventory counts, component declarations, SBOM digest and selected observed Mach-O paths, hashes and load commands (QtNetwork, Brotli, OpenSSL and Python framework) in the runner log. The complete JSON is created on the runner; no artifact upload is added. Detach the mounted image on exit. No personal files or public binary publication.

Run locally after an authorized build: `bash packaging/macos/audit_dmg.sh dist/macos`. The output is a new `*.cdx.json` in the build output directory. It will refuse an existing SBOM. The existing generator CLI remains compatible; `--reference-app` is optional.

Six portable regression tests cover equality, file change, link target change, missing/added files, regular-file replacement by a symlink, and empty inventory rejection. CI and mounted-image acceptance are pending until the workflow completes.

## Interpretation and outstanding work

The generator's library declarations are based on pinned sources and earlier audit evidence, not automatically verified library versions. Actual file hashes, symlink targets and Mach-O load commands are observed. The output retains the CycloneDX incomplete-third-party composition indicator; it is not a comprehensive vulnerability scan, native runtime probe, or proof of complete static attribution. Brotli can be statically linked or resolved dynamically, so lack of a named dylib does not prove absence. Follow-up: verify actual native runtime versions, linkage and static component provenance; complete Qt correspondence and security disposition, ACL/network/native acceptance, Developer ID signing/notarization and final-package verification. Public DMG remains blocked.
