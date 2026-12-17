# Aktieportefølje

Et privat, **read-only** værktøj til din Nordnet-portefølje. Det læser Nordnets
CSV-eksport, henter gratis kurser og bygger et dashboard med analyser og dansk
skatteberegning, herunder en simulator til tab-høst og gevinst-høst.

Værktøjet har ingen adgang til din Nordnet-konto. Det kan ikke handle, flytte
penge eller ændre noget. Det eneste netværkskald er til offentlige kursdata hos
Yahoo Finance.

## Det kan værktøjet

- **Overblik:** samlet værdi, dagens udvikling, formue over tid mod dine indskud og mod
  "hvad hvis alle indskud var gået i MSCI World", fordeling på sektor, land, valuta og konto.
- **Beholdning:** porteføljekort, kurs, 90-dages graf, vægt, kostpris og urealiseret gevinst pr. papir.
- **Skat:**
  - aktieindkomst for året (realiseret efter gennemsnitsmetoden, udbytte og lagerbeskatning af ABIS-fonde),
  - progressionsgrænsen (dobbelt for ægtepar) og fremført tab,
  - 17 % lagerbeskatning af aktiesparekontoen og plads til flere indskud,
  - en simulator, hvor du vælger salg og straks ser virkningen på årets skat,
  - knapper der foreslår tab-høst (komme under grænsen) og gevinst-høst (udnytte 27 %).
- **Afkast og risiko:** tidsvægtet afkast mod benchmark, volatilitet, største fald, Sharpe, beta,
  månedsafkast og korrelation mellem dine største positioner.
- **Udbytte** pr. år og pr. papir og forventet udbytte de næste 12 måneder.
- **Handler og kurtage** pr. år.

## Windows-program (det nemme valg)

Til andre, der vil bruge værktøjet: send dem [VEJLEDNING-WINDOWS.md](VEJLEDNING-WINDOWS.md) eller linket
[Aktieportefolje.exe](https://github.com/rasmustwin/aktieportefolje/releases/latest/download/Aktieportefolje.exe).
Programmet installerer sig selv, åbner en side i browseren til upload af Nordnet-filer og opsætning,
og viser dashboardet lokalt på `http://127.0.0.1:8765`. Data ligger i `Dokumenter\Aktieportefolje`.

### Udgiv en ny version

1. Læg ændringerne på `main`.
2. Gå til **Actions → Windows-program → Run workflow**, skriv et højere versionsnummer (fx `0.4.1`) og evt. hvad der er nyt.
3. GitHub tester, bygger `Aktieportefolje.exe`, prøvekører den og udgiver den. Programmet hos brugerne viser så "Ny version er klar".

Du kan også starte programmet på Mac eller Linux med `portefolje app`.

## Opsætning (Mac)

Kræver Python 3.11 eller nyere (`brew install python@3.12`).

```bash
git clone https://github.com/<dig>/aktieportefolje.git
cd aktieportefolje
./scripts/installer.sh
```

1. **Eksportér fra Nordnet:** log ind på nordnet.dk → Mine sider → Transaktioner. Vælg alle konti
   og perioden fra kontoens start til i dag, og tryk Eksportér. Læg filerne i `data/nordnet/`.
   Gamle og nye eksporter må gerne ligge side om side. Dubletter fjernes automatisk.
2. **Ret `config.toml`:** dine depotnumre (kolonnen "Depot" i filen), om du er gift, og evt.
   kostpris for aktier flyttet ind uden kostpris.
3. **Byg dashboardet:**

   ```bash
   ./scripts/opdater.sh --aaben
   ```

   Dashboardet ligger i `output/dashboard.html` og er én fil, der virker uden internet.

### Automatisk opdatering

```bash
./scripts/automatisk.sh          # opdaterer hver hverdag kl. 18.30
./scripts/automatisk.sh fjern    # slår det fra
```

Kurser og valuta opdateres automatisk. Nye handler kommer med, når du lægger en ny eksport i
`data/nordnet/`, fx en gang om måneden og altid før nytår.

### Andre kommandoer

```bash
.venv/bin/portefolje skat        # årets skat og forslag i terminalen
.venv/bin/portefolje opdater --offline   # byg kun med gemte kurser
```

## Sikkerhed og privatliv

- Ingen login, ingen API-nøgler, ingen adgangskoder. Værktøjet kender ikke din Nordnet-konto.
- Koden indeholder ingen kald, der kan handle eller skrive noget. En test (`tests/test_core.py`)
  fejler, hvis nogen tilføjer POST/PUT/DELETE-kald eller Nordnets ordre-endpoints.
- Dine data (`data/`, `config.toml`, `output/` og alle `.csv`) er udelukket i `.gitignore` og
  kommer aldrig i GitHub.
- Senere kan et valgfrit live-modul hente beholdningen direkte. Det skal i så fald bygges med en
  spærre, der kun tillader læsning.

## Sådan regnes skatten

| Kontotype | Papir | Metode |
|---|---|---|
| Frit depot | Aktier, udloddende fonde | Realisation, gennemsnitsmetoden i DKK inkl. kurtage |
| Frit depot | Akkumulerende fonde og ETF'er (ABIS-listen) | Lager: årets værdiændring |
| Frit depot | Udbytte | Aktieindkomst. Udbytteskat trukket i kilden vises separat |
| Aktiesparekonto | Alt | 17 % af årets afkast, tab fremføres |

Satser og grænser står i `portefolje/config.py` og kan overskrives i `config.toml`.
Skattetypen gættes ud fra navnet. Læg Skattestyrelsens ABIS-liste (xlsx) i `data/` for at bruge den
officielle liste, eller tving typen under `[klassifikation]`.

**Forbehold:** værktøjet giver et godt estimat, men det er ikke skatterådgivning. Tjek altid mod
årsopgørelsen og forskudsopgørelsen på skat.dk. Overførsel af tab til ægtefælle og særregler for
unoterede aktier er ikke modelleret.

## Udvikling

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q
```

Kursdata: [yfinance](https://github.com/ranaroussi/yfinance). Grafer: [Apache ECharts](https://echarts.apache.org) (Apache-2.0, ligger i `portefolje/static`).


## Fanerne

- **Overblik:** nøgletal, formue, fordeling, stemning i nyhederne, seneste nyheder om dine aktier, forslag og indsigter.
- **Beholdning:** porteføljekort, konto/sektor/aktie, hvad du ejer gennem fonde, og tabellen med alle positioner.
- **Afkast og risiko:** afkast mod markedet, fald fra toppen, risikobidrag, risiko mod afkast og korrelation.
- **Signaler:** signaler pr. aktie, nyhedspuls og alle nyheder.
- **Skat, Udbytte, Handler, Admin.**

## Signaler

Signaler-fanen viser signaler og nøgletal, ikke råd:

- **Signaler pr. aktie:** kvalitet, pris, momentum, vækst, analytikere og stemning i nyhederne som score fra 0 til 100 inden for dine aktier og overvågningslisten.
- **Advarselslamper** og hvad et salg betyder for skatten.
- **Nyheder og stemning:** overskrifter fra de seneste 30 dage pr. aktie, scoret fra −1 til +1 med en finansordliste og vægtet efter alder, plus analytikernes op- og nedjusteringer. Vises som nyhedspuls, samlet nyhedsfeed og i detaljevisningen. Nyhederne hentes højst hver 4. time og gemmes i `data/cache/news.json`.

Nøgletal og analytikerdata hentes fra Yahoo Finance én gang om dagen. Tilføj egne aktier under `[overvaagning]` i `config.toml`.

Tryk **Ctrl+K** (eller **⌘K** på Mac, eller **/**) for at søge efter aktier, faner og handlinger.
