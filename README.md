# Guldmaskinen

Holder øje med **Large Radiant Shard** på WoW Forever, EU PvP (Alliance), og sender push via ntfy:

- **KØB**: billigste pris er mindst 15 % under normalen. Du får besked igen, når du kan sælge dem 12 % dyrere (ca. +6 % efter AH-cut).
- **SÆLG**: billigste pris er mindst 8 % over normalen. Så skal dine farmede shards sælges.
- Normalen er midterprisen (median) af den billigste pris de sidste 24 timer, så niveauerne følger markedet.

## Sådan kører den
`.github/workflows/guldmaskinen.yml` kører `build.py` hvert 20. minut. Den henter shard-prisen, skriver `site/state.json`, udgiver siden på GitHub Pages og sender push til ntfy-emnet i hemmeligheden `NTFY_TOPIC`.

- Skift faction i `config.json` (`alliance` eller `horde`).
- Reglerne står øverst i `build.py`.
- Test reglerne på de sidste 7 dage: `python3 build.py --replay`

Priser: [Data by Umbral Market](https://umbralmarket.com/forever), fra Blizzards AH-data. Der er ingen garanti, så tjek altid prisen i spillet.
