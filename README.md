# Векторні тайли України (PMTiles)

Офлайн-карти України з даних OpenStreetMap у форматі [PMTiles](https://github.com/protomaps/PMTiles)
за схемою [OpenMapTiles](https://openmaptiles.org/schema/), з назвами українською та англійською.
Їх збирає GitHub Actions раз на місяць і публікує як реліз.

## Файли релізу

| Файл | Що в ньому | Масштаби |
| --- | --- | --- |
| `UA-overview.pmtiles` | уся країна, загальний план | 0–7 |
| `UA-05-vinnytsia-oblast.pmtiles` та інші | одна область, Крим, Київ або Севастополь | 8–14 |
| `manifest.json` | перелік файлів із розмірами й SHA-256 | — |

На дрібних масштабах один тайл накриває кілька областей, тож вони лежать лише в огляді, а
файли областей починаються з масштабу 8. Сусідні області мають спільні тайли вздовж межі:
обидва файли містять їх однаковими.

Останній реліз завжди доступний за постійними адресами:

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

## Як збирається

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
