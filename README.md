# Офлайн-карти України (PMTiles)

Файли [PMTiles](https://github.com/protomaps/PMTiles), які збирає GitHub Actions і публікує як
релізи:

- **векторні карти** з даних OpenStreetMap за схемою
  [OpenMapTiles](https://openmaptiles.org/schema/), з назвами українською та англійською —
  раз на місяць, релізи `maps-*`;
- **супутникові знімки** Sentinel-2 (10 м на піксель), для кожної області мозаїка з
  найновіших безхмарних знімків — щотижня, релізи `imagery-*`;
- **висоти** Copernicus DEM (30 м) для відмивки рельєфу, горизонталей і профілів — релізи
  `dem-*`.

Що можна завантажити зараз, перелічує [`catalog.json`](#catalogjson).

## Векторні карти: файли релізу

| Файл | Що в ньому | Масштаби |
| --- | --- | --- |
| `UA-overview.pmtiles` | уся країна, загальний план | 0–7 |
| `UA-05-vinnytsia-oblast.pmtiles` та інші | одна область, Крим, Київ або Севастополь | 8–14 |
| `manifest.json` | перелік файлів із розмірами й SHA-256 | — |
| `regions.geojson` | межі областей (спрощені до ~50 м) з назвами | — |

На дрібних масштабах один тайл накриває кілька областей, тож вони лежать лише в огляді, а
файли областей починаються з масштабу 8. Сусідні області мають спільні тайли вздовж межі:
обидва файли містять їх однаковими.

Останній реліз векторних карт завжди доступний за постійними адресами:

```
https://github.com/fand1l/wmap_maps/releases/latest/download/manifest.json
https://github.com/fand1l/wmap_maps/releases/download/<release>/<file>
```

### manifest.json

```json
{
  "format": 2,
  "release": "maps-20261204-r7",
  "schema": "openmaptiles",
  "osm_timestamp": "2026-12-03T21:21:02Z",
  "planetiler_version": "0.11.1",
  "attribution": "…",
  "files": [
    {
      "id": "UA-32",
      "kind": "region",
      "name:uk": "Київська область",
      "name:en": "Kyiv Oblast",
      "file": "UA-32-kyiv-oblast.pmtiles",
      "bytes": 64912345,
      "sha256": "…",
      "min_zoom": 8,
      "max_zoom": 14
    }
  ]
}
```

`kind` — `overview` або `region`; `id` області — код ISO 3166-2. `release` — тег релізу, з
якого брати файли. Ті самі `wmap:kind`, `wmap:region` і `wmap:osm_timestamp` записані в
метадані кожного архіву.

## Супутникові знімки

Для кожної області — файл `UA-05-vinnytsia-oblast-sentinel2.pmtiles` і т. д.: тайли WebP,
масштаби 8–14, з запасом в один тайл масштабу 14 за межею області. Кожен піксель — з
найновішого знімка Sentinel-2 рівня 2A, на якому там видно землю, а не хмару чи її тінь, за
120 днів до дня збірки ([`scripts/imagery.py`](scripts/imagery.py)):

1. Знімки шукаються в каталозі [Earth Search](https://element84.com/earth-search/) (Element 84,
   відкриті дані [Sentinel-2 на AWS](https://registry.opendata.aws/sentinel-2-l2a-cogs/)),
   окрім тих, де хмари вкривають понад 95 % сцени.
2. Область ділиться на блоки — тайли масштабу 10 (4096 × 4096 пікселів масштабу 14). Для
   кожного блоку за класифікацією сцени (SCL) спершу беруться знімки, де блок майже без хмар
   (до 10 %), від найновішого; далі — де хмар до 40 %; далі — усі, разом із серпанком. Від
   хмар і їхніх тіней відступається 100–150 м. Що лишилося порожнім (здебільшого світлі
   дахи, які класифікація вважає хмарою), береться з найменш хмарного знімка.
3. Кольори — готове зображення в природних кольорах (TCI), яке ESA робить для кожної сцени.

Дні знімків і частка покритої площі — у `manifest.json` релізу (`captured_from`,
`captured_to`, `coverage`) і в метаданих архіву (`wmap:captured_from`, `wmap:captured_to`,
`wmap:layer` = `imagery`).

Збирає [`.github/workflows/imagery.yml`](.github/workflows/imagery.yml), щопонеділка, усі
області паралельно. Вручну: Actions → Imagery → Run workflow, можна вказати лише деякі області
(`UA-30 UA-32`) і інший період. Якщо збірка якоїсь області не вдалася, каталог лишає для неї
знімки з попереднього релізу.

## Висоти

Для кожної області — файл `UA-05-vinnytsia-oblast-dem.pmtiles` і т. д.: висоти
[Copernicus DEM GLO-30](https://registry.opendata.aws/copernicus-dem/) (випуск 2021, крок
30 м), перенесені білінійно на тайли масштабу 12 (близько 24 м на піксель) і нижчі масштаби
до 8 як середні з чотирьох ([`scripts/dem.py`](scripts/dem.py)). Тайли — WebP без втрат у
кодуванні Terrarium: висота = R · 256 + G + B / 256 − 32768 м, округлена до 0,25 м; море — 0 м.
Застосунок малює з них відмивку рельєфу й горизонталі, показує висоту й будує профілі.

Copernicus DEM — модель поверхні: у лісі це висота верхівок дерев, у місті — дахів, а не
земля під ними.

Збирає [`.github/workflows/dem.yml`](.github/workflows/dem.yml) лише вручну (Actions → Heights
→ Run workflow): висоти не змінюються, тож досить зібрати їх раз і знову, коли зміняться межі
областей. Реліз `dem-РРРРММДД-rN` з `manifest.json` (найнижча й найвища точка кожної області).

## catalog.json

Реліз `catalog` (не «останній») містить `catalog.json` — усе, що можна завантажити зараз:
векторні карти з найновішого релізу `maps-*` і для кожної області знімки й висоти з
найновіших релізів `imagery-*` і `dem-*`, де вони є. Оновлюється після кожної збірки
([`.github/workflows/catalog.yml`](.github/workflows/catalog.yml),
[`scripts/catalog.py`](scripts/catalog.py)).

```
https://github.com/fand1l/wmap_maps/releases/download/catalog/catalog.json
```

```json
{
  "format": 3,
  "generated": "2026-12-07T06:40:20Z",
  "vector": {
    "schema": "openmaptiles",
    "osm_timestamp": "…",
    "attribution": "…",
    "files": [{ "id": "UA-32", "kind": "region", "file": "…", "release": "maps-…", "…": "як у manifest.json" }]
  },
  "imagery": {
    "attribution": "Contains modified Copernicus Sentinel data 2026",
    "files": [
      {
        "id": "UA-32",
        "kind": "region",
        "name:uk": "Київська область",
        "name:en": "Kyiv Oblast",
        "file": "UA-32-kyiv-oblast-sentinel2.pmtiles",
        "release": "imagery-20261207-r1",
        "bytes": 61234567,
        "sha256": "…",
        "min_zoom": 8,
        "max_zoom": 14,
        "captured_from": "2026-10-05",
        "captured_to": "2026-11-30",
        "coverage": 0.9993
      }
    ]
  },
  "dem": {
    "attribution": "produced using Copernicus WorldDEM-30 © DLR e.V. …",
    "encoding": "terrarium",
    "files": [{ "id": "UA-32", "file": "UA-32-kyiv-oblast-dem.pmtiles", "release": "dem-…", "lowest": 92.1, "highest": 273.4, "…": "як у знімків, без дат" }]
  }
}
```

Кожен файл береться з релізу, названого в `release`. Старі релізи `imagery-*`, `dem-*` і `maps-*` можна
видаляти вручну, коли каталог на них уже не посилається.

## Як збираються векторні карти

[`.github/workflows/build.yml`](.github/workflows/build.yml):

1. Витяг OSM для України з [Geofabrik](https://download.geofabrik.de/europe/ukraine.html),
   перевірка MD5.
2. [Planetiler](https://github.com/onthegomap/planetiler) 0.11.1 (jar перевіряється за SHA-256)
   будує один архів на масштаби 0–14.
3. Межі областей — відносини OSM з `admin_level=4`
   ([`scripts/regions.py`](scripts/regions.py)).
4. [go-pmtiles](https://github.com/protomaps/go-pmtiles) 1.31.2 вирізає огляд і області
   ([`scripts/finalize.py`](scripts/finalize.py) додає метадані й `manifest.json`).

Збірку можна запустити вручну: Actions → Build → Run workflow. GitHub вимикає запуск за
розкладом, якщо в репозиторії 60 днів не було змін; тоді його вмикають там само кнопкою
Enable workflow.

## Ліцензії

- Дані: © [учасники OpenStreetMap](https://www.openstreetmap.org/copyright), ліцензія
  [ODbL 1.0](https://opendatacommons.org/licenses/odbl/). Показуючи карту, треба вказувати
  «© OpenStreetMap contributors».
- Схема тайлів: © [OpenMapTiles](https://github.com/openmaptiles/openmaptiles), ліцензія
  [CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- Дрібномасштабні дані — [Natural Earth](https://www.naturalearthdata.com/) (суспільне
  надбання) та полігони води з [osmdata.openstreetmap.de](https://osmdata.openstreetmap.de/)
  (ODbL).
- Супутникові знімки: дані Copernicus Sentinel, вільне використання за
  [правовою приміткою](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice)
  ESA. Показуючи знімки, треба вказувати «Contains modified Copernicus Sentinel data <рік>».
- Висоти: Copernicus DEM GLO-30, вільна ліцензія для широкого загалу. Для зміненої продукції
  вона вимагає примітки «produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus
  Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all
  rights reserved» і застереження «The organisations in charge of the Copernicus programme by
  law or by delegation do not incur any liability for any use of the Copernicus WorldDEM-30».
