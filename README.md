# Weather-App-Data

The scheduled weather job for [Weather App](https://github.com/BrandonChurch93/Weather-App).

Weather App shows real weather from free United States government sources that need no key. Some of those sources are too large for a phone, or cannot be read by a browser. This repo holds the job that fetches them on a schedule, repacks them small and publishes the result as plain files.

## What is here

| Path | What it is |
|---|---|
| `.github/workflows/job.yml` | The one workflow of the job. A run starts every 10 minutes, looks at what is already published and at what NOAA has posted, and does every task that is due. Each run starts the next one (`job/next.sh`); the cron line is kept as a restart. If the runs ever stop, `gh workflow run job.yml` starts them again. |
| `job/` | The job's code: `tasks.py` (the tasks), `lib.py` (fetching, decoding, the grid, packing), `due.py` (is a task due), `merge.py` and `publish.sh` (put one task's files into the published bundle), `landed.sh` (reads the public address after a publish; the publish fails if the address does not show it), `newid.sh` (after such a failure, one date line in `keepalive.txt`, so the next run deploys under a new commit). |
| `.github/workflows/measure-*.yml`, `measure/` | Short measures of the schedule, the runner and the publishing limits. They switch themselves off when they end. |
| `keepalive.txt` | One date line a week, so the schedule is never switched off for want of activity, and one when a publish does not reach the public address. It is the only path the job commits. |

## What it publishes

The job publishes to GitHub Pages straight from the workflow. It makes no commit for data.

Base address: `https://brandonchurch93.github.io/Weather-App-Data/`

| File | Holds |
|---|---|
| `index.json` | The only file with a fixed name. For each family: when it was written, its files, and the source's own time. |
| `forecast/{run}/` | Map fields for the next hours, from NOAA's HRRR model. |
| `now/{valid}/` | Map fields for the current hour, from HRRR. |
| `rain/` | Rain rate now, from NOAA's MRMS radar mosaic. |
| `storms/index.json` | The active tornado and severe thunderstorm warnings, from the National Weather Service warnings feed. `blocksBuilt` is true when the radar blocks below were built on that run. |
| `storms/{id}/{time}-levels.png`, `storms/{id}/{time}.json` | For each warning, at most 8 at a time (tornado warnings first, then the highest wind gust tag, then the newest), a box of radar reflectivity round the warning polygon on all 33 MRMS height levels, with the echo top, a profile by height, and the matching ProbSevere cell's flash rate and motion. Built only while a warning is in force. |
| `sky/aurora.json` | NOAA's northern lights forecast, cut to the lower 48. |
| `far/index.json`, `far/meta.json`, `far/pres-{hour}.png` | Surface pressure for the next hours over Alaska, Hawaii, Puerto Rico and the Virgin Islands, from NOAA's GFS model. One picture for each of 24 hours, named by its hour of the day in UTC and written over at each new run, four times a day. `far/index.json` names the pictures and holds the time they were made and the model run's time. It is not listed in `index.json`. |

## Sources and credit

- National Weather Service: `https://api.weather.gov`
- NOAA HRRR: `https://noaa-hrrr-bdp-pds.s3.amazonaws.com`
- NOAA GFS: `https://noaa-gfs-bdp-pds.s3.amazonaws.com`
- NOAA MRMS and ProbSevere: `https://noaa-mrms-pds.s3.amazonaws.com`
- NOAA Space Weather Prediction Center: `https://services.swpc.noaa.gov`

The data is public NOAA data, repacked. It is altered (cut, resampled and rounded) and is not the original. No endorsement by NOAA or the National Weather Service is implied.

## Rules of the job

- No key, no secret, no paid service. Its only credential is the token GitHub gives every workflow run.
- Every call it makes sends `User-Agent: Weather-App-Data (https://github.com/BrandonChurch93/Weather-App)`.
- This repo stays public for as long as the app is up: the app reads these files.
