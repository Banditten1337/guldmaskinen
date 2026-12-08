# Guldmaskinen

AH-flip til WoW Forever, EU PvP. Den viser, hvad du skal købe og sælge, og hvornår. Push-beskederne kommer via ntfy.

- **Køb nu**: få billige stk i et marked, hvor resten stadig ligger på normalprisen. Varer i markeder, der er ved at falde, bliver sorteret fra.
- **Nat og dag**: varer med et fast døgnmønster. Hver dag er testet mod mønsteret fra de andre dage.
- **Mine varer**: viser, hvornår du skal sælge, og til hvilken pris.

## Sådan kører den
`.github/workflows/guldmaskinen.yml` kører `build.py` hvert 20. minut. Den henter priser, skriver `site/state.json`, udgiver siden på GitHub Pages og sender push til ntfy-emnet i hemmeligheden `NTFY_TOPIC`.

## Indstillinger
- `config.json`: faction og budget, som push-beskederne bruger.
- `holdings.json`: dine køb. Siden skriver dem her, når synk er slået til.
- Reglerne står øverst i `engine.py` (`RULES`, `TIMING_RULES`).

Priser: [Data by Umbral Market](https://umbralmarket.com/forever), fra Blizzards AH-data. Der er ingen garanti, så tjek altid prisen i spillet.
