# Aktieportefølje på Windows

Dit eget dashboard over din Nordnet-portefølje med afkast, risiko, skat, udbytte og nyheder.
Alt bliver på din pc. Programmet kan kun læse dine filer. Det kan ikke handle, flytte penge eller ændre noget hos Nordnet.

## Installér (2 minutter)

1. Hent programmet: **[Aktieportefolje.exe](https://github.com/rasmustwin/aktieportefolje/releases/latest/download/Aktieportefolje.exe)**
2. Dobbeltklik på filen.
   - Windows siger måske **"Windows beskyttede din pc"**, fordi programmet ikke er købt-signeret. Klik **Flere oplysninger → Kør alligevel**.
3. Programmet lægger sig selv på pc'en og laver genvejen **Aktieportefølje** på skrivebordet og i Start-menuen. Filen i Overførsler kan du slette bagefter.
4. Browseren åbner en side, hvor du:
   - henter dine transaktioner fra Nordnet: **nordnet.dk → Mine sider → Transaktioner**, vælg alle konti og hele perioden, og tryk **Eksportér**
   - trækker filerne ind på siden
   - vælger, hvilket depot der er aktiesparekonto, og om du er gift
   - trykker **Byg mit dashboard**. Første gang tager det et par minutter.

## Brug

- Åbn genvejen **Aktieportefølje**. Dashboardet vises med det samme, og nye kurser og nyheder hentes i baggrunden.
- Nye handler: lav en ny eksport fra Nordnet en gang imellem, fx en gang om måneden og før nytår, og upload den under **Admin → Upload nye Nordnet-filer**.
- Programmet lukker selv, når du har lukket fanen i et kvarter.

## Opdateringer

Når der er en ny version, viser dashboardet **"Ny version er klar"**. Klik **Opdatér nu**. Det tager et halvt minut, og dine filer og indstillinger bevares.

## Hvor ligger mine data?

I mappen **Dokumenter\Aktieportefolje**. Her ligger dine Nordnet-filer, indstillingerne (`config.toml`) og det færdige dashboard. Vil du starte forfra, så slet mappen.
