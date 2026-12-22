# Versies en releases

MVD heeft één versie voor de server, de agent op een machine en de verifier. Die staat bij
**Instellingen > Over**, in `mvd --version`, in `mvd-agent --version` en in `/health`.

De nummers volgen [Semantic Versioning](https://semver.org): `0.0.1-alpha.N` zolang de kern gebouwd
wordt, `0.1.0-beta.N` als die stabiel genoeg is voor testers. Git-tags heten `v<versie>`.

## Een release maken

1. Op een verse branch: `python3 tools/release.py 0.0.1-alpha.2`, daarna `uv lock`. Het eerste
   commando zet het nummer overal neer en geeft het deel "Niet uitgebracht" van `CHANGELOG.md` zijn
   nummer en datum.
2. Open een pull request met alleen deze wijzigingen. Noem daarin elke gedeelde standaard die nieuw
   is sinds de vorige release en nog niet is toegepast ([standards.md](standards.md)).
3. Merge als elke controle groen is. De workflow `release.yml` zet de tag op die commit.

Een tag wordt nooit verplaatst of opnieuw gebruikt; een fout krijgt het volgende nummer. Alleen docs
wijzigen vraagt geen release. Een release maken zet niets live: dat blijft een aparte stap van de
beheerder.
