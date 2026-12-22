# Versions and releases

MVD has one version for the server, the agent on a machine and the verifier. It stands in
**Settings > About**, in `mvd --version`, in `mvd-agent --version` and in `/health`.

Numbers follow [Semantic Versioning](https://semver.org): `0.0.1-alpha.N` while the core is being
built, `0.1.0-beta.N` once it is stable enough for testers. Git tags are `v<version>`.

## Make a release

1. On a fresh branch: `python3 tools/release.py 0.0.1-alpha.2`, then `uv lock`. The first command
   writes the number everywhere and gives the "Unreleased" part of `CHANGELOG.md` its number and date.
2. Open a pull request with only these changes. Name in it any shared standard that is new since
   the last release and not applied yet ([standards.md](standards.md)).
3. Merge it when every check is green. The workflow `release.yml` puts the tag on that commit.

A tag is never moved or used again; a mistake gets the next number. Docs alone need no release.
Making a release does not deploy it: that stays a separate step of the maintainer.
