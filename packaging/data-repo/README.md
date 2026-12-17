# Mine porteføljedata (privat)

Dette repo er privat og indeholder dine Nordnet-eksporter og indstillinger.
GitHub bygger dine tal hver hverdag og lægger dem i grenen `ud`, som mobil-appen henter.

## Nye handler

1. Eksportér transaktioner fra Nordnet (Mine sider → Transaktioner → Eksportér).
2. Her på GitHub: åbn mappen `data/nordnet`, vælg **Add file → Upload files**, træk filen ind og tryk **Commit changes**.
3. Efter et par minutter har appen de nye tal.

## Indstillinger

Ret `config.toml` direkte her på GitHub (blyanten). Fx gift, depoter og kostpriser.

## Læsenøgle til appen

GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token:
- Repository access: **Only select repositories** → dette repo
- Permissions: **Contents: Read-only**
Indsæt nøglen i appen under "Hent automatisk fra dit private GitHub-repo".
