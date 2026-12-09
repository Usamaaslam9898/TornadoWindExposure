# Tornado Exposure of U.S. Wind Farms

**Author:** Muhammad Usama Aslam (usama98@iastate.edu), Iowa State University

**Course:** URP 5560 GIS Programming and Automation, Fall 2026, final project

`TornadoWindExposure.pyt` is a Python toolbox for ArcGIS Pro. It maps where strong tornadoes (EF2 or stronger) and wind turbines overlap in the 48 contiguous states, and it estimates the chance that each wind farm is struck within 25 years.

![Chance per year that a point lies inside the damage path of an EF2+ tornado, and every U.S. wind turbine](output/maps/map_hazard.png)

## Run it

Written and tested with ArcGIS Pro 3.5.

**In ArcGIS Pro**

1. Download this repository (**Code > Download ZIP**) and keep its files together.
2. In the Catalog pane, right-click **Toolboxes**, choose **Add Toolbox** and pick `TornadoWindExposure.pyt`.
3. Run the three tools in order. You can keep every default.

| Tool | What it does | Time |
|---|---|---|
| 1 Download Data | Downloads the five input files (about 50 MB) into `data/`. A file that is already there is not downloaded again. | under a minute |
| 2 Analyze Tornado Exposure | Builds the layers in `output/TornadoWindExposure.gdb` and the tables in `output/tables/`. | about 2 minutes |
| 3 Make Maps and Charts | Draws 15 maps and charts as PNG files in `output/maps/`. | about 10 seconds |

These times are for a folder on the computer's own drive. In a cloud-synced folder (Box Drive, OneDrive) tool 2 writes its many small geodatabase files more slowly: it took 9 minutes in a Box Drive folder.

Tested on 8 December 2026 with only the `.pyt` file in an empty folder and every default kept: the three tools ran without warnings and gave the tables and maps in `output/`.

**Without opening ArcGIS Pro**, with the Python that comes with it:

```
"C:\Program Files\ArcGIS\Pro\bin\Python\Scripts\propy.bat" TornadoWindExposure.pyt all
```

Give `download`, `analyze` or `maps` in place of `all` to run one step.

**In the ArcGIS Pro notebook** (builds the maps inside ArcGIS Pro)

1. Open `TornadoWindExposure.aprx` in ArcGIS Pro.
2. In the Catalog pane, open **Folders**, then the project folder, and double-click `TornadoWindExposure.ipynb`.
3. Run all cells (**Run All**). A run takes about 3 minutes (12 minutes in a Box Drive folder).

The notebook runs the three tools, joins the state table to the state polygons (Join Field), exports seven shapefiles to `output/shapefiles/`, builds three maps in the project with `arcpy.mp` (graduated colors, a definition query, labels), puts each map on a layout with a legend, north arrow and scale bar, exports the layouts as PDF and PNG to `output/layouts/` and saves the project. Running it again replaces its maps, layouts and files.

Every tool has a **Project Folder** parameter that starts as the folder of the toolbox, so the folder can be moved anywhere. The downloads in `data/` are never changed: the tools work on copies in the output geodatabase.

## Settings of tool 2

| Parameter | Default |
|---|---|
| First Year of the Hazard Period | 1995 (path width is the maximum width from 1995 on) |
| Weakest Tornado Counted as a Strike | EF2 |
| Hexagon Size | 2,500 square kilometers |
| Neighborhood Radius | 150 kilometers |
| Wind Farm Planning Horizon | 25 years |
| Monte Carlo Relocations per Tornado | 5,000 |

## Input data

All of it is public and is downloaded by tool 1.

| Data | Source | Link |
|---|---|---|
| Tornado records, 1950-2025 | NOAA/NWS Storm Prediction Center, Severe Weather Database | https://www.spc.noaa.gov/wcm/data/1950-2025_actual_tornadoes.csv |
| Wind turbines (place, capacity, project, year online) | Hoen et al., U.S. Wind Turbine Database (USGS, ACP, LBNL), https://doi.org/10.5066/F7TX3DN0 | https://energy.usgs.gov/uswtdb/assets/data/uswtdbCSV.zip |
| States | U.S. Census Bureau, 2024 cartographic boundary file, 1:500,000 | https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip |
| Counties (close-up map only) | same | https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_county_500k.zip |
| Places (close-up map only) | same | https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_place_500k.zip |

The results below come from version 9.1 of the turbine database (September 2026). The link always gives the newest version, so later runs can differ a little.

## Method

1. **Download** the three datasets.
2. **Swaths.** Every tornado record becomes a track line (drawn with an insert cursor, then Project to Albers equal area) and then a damage swath: the line buffered by half of its reported path width (Pairwise Buffer).
3. **Hazard map.** A hexagon grid (Generate Tessellation, Pairwise Clip to land) gets the EF2+ swath area of 1995-2025 in every hexagon (Tabulate Intersection). Chance per year = swath area / hexagon area / number of years.
4. **Smoothing and hot spots.** The chance is averaged over the hexagons within 150 km (Neighborhood Summary Statistics), and tornado counts are tested for hot and cold spots (Hot Spot Analysis, Getis-Ord Gi*).
5. **Turbines inside swaths.** A spatial join finds every turbine inside a swath. A turbine counts only if its wind farm was already online in the year of the tornado.
6. **Wind farms.** Mean Center, Summary Statistics and Join Field build one point per wind farm. In a Monte Carlo simulation (numpy) every EF2+ track is moved to a random place within 150 km, 5,000 times. The share of trials in which a moved swath covers at least one turbine of a farm gives its strike rate, and chance in 25 years = 1 - exp(-rate x 25).

## Output

| File | Content |
|---|---|
| `output/tables/key_numbers.csv` | the totals quoted on the poster |
| `output/tables/exposure_by_region.csv`, `exposure_by_state.csv` | capacity, hazard and expected exposure of every region and state |
| `output/tables/exposure_by_wind_farm.csv` | every wind farm with its strike rate and chance in 25 years, most exposed first |
| `output/tables/tornado_turbine_encounters.csv` | every tornado whose swath crossed operating turbines |
| `output/tables/observed_vs_expected_by_year.csv` | turbines recorded inside EF2+ swaths each year, and the number the hazard map expects |
| `output/tables/capacity_by_year_and_chance.csv` | wind capacity online in each year, split by the farms' chance of an EF2+ strike in 25 years |
| `output/maps/` | hazard map, wind farm map, state map of the exposure, key map of the study regions, close-up of the 21 May 2024 Greenfield, Iowa tornado, four charts (regions, capacity growth, months, recorded against expected) and six small pictures of the method steps |
| `output/TornadoWindExposure.gdb` | `tornado_tracks`, `tornado_swaths`, `hex_hazard`, `turbines`, `turbine_swath_pairs`, `encounters`, `wind_farms`, `states`, `regions`, `conus`; the notebook adds `states_exposure`, `exposure_by_state` and `strong_tornado_paths` |
| `output/shapefiles/` | made by the notebook: `hex_hazard`, `strong_tornado_paths` (EF2+, 1995-2025), `turbines`, `wind_farms`, `encounters`, `states_exposure` (states joined to their exposure), `regions` |
| `output/layouts/` | made by the notebook: the three ArcGIS Pro layouts (`tornado_hazard`, `wind_farm_strike_chance`, `exposure_by_state`) as PDF and PNG |
| `TornadoWindExposure.aprx` | ArcGIS Pro project with the maps *Tornado hazard*, *Wind farm strike chance* and *Exposure by state* and a layout of each |

The downloads in `data/` and the geodatabase are not stored in this repository, because they are large and the tools make them again: tool 1 downloads the data and tool 2 builds the geodatabase. Everything else in `output/` is here.

## Results (run of 8 December 2026)

- 73,378 tornado records and 77,374 turbines (159 GW) in 1,742 wind farms.
- 62 tornadoes crossed operating turbines from 2010 to 2025; 33 of them were rated EF2 or stronger.
- 39% of U.S. wind capacity is in farms with a chance of 10% or more of an EF2+ strike in 25 years (327 of the 1,742 farms). The highest chance is 53% (Wagon Wheel Wind and Traverse Wind, Oklahoma). This is the chance of a whole farm: that at least one EF2+ tornado path covers at least one of its turbines. One turbine's chance is much lower; a large farm (50 MW or more) is typically about 18 times as likely to be struck as one of its turbines.
- Tornado Alley holds 55% of the capacity and 76% of the expected exposure. The hazard in Dixie Alley is 3.4 times as high, but only 0.2% of the capacity stands there.
- Oklahoma, Iowa and Kansas hold 23% of the capacity and 58% of the exposure.
- The share of capacity in farms with a 10% or higher chance of a strike grew from 14% in 2005 to 39% in 2025.
- 60% of the tornadoes that crossed operating turbines came in March, April or May.
- Check: 165 turbines were recorded inside EF2+ swaths in 1995-2025; the hazard map expects 177. Over 2005-2025, the years in the poster's chart, that is 7.9 recorded and 8.3 expected a year.

**Limits.** The records give a straight line and the maximum width of each path, so the swaths are larger than the real damage. A turbine inside a swath was exposed; the tables do not say that it was damaged.

## Where the course requirements are in the code

| Requirement | Where in `TornadoWindExposure.pyt` |
|---|---|
| String, list and number types; list and string methods | settings at the top (`SPC_URL`, `REGIONS`, `HEX_KM2`); `.strip()`, `.upper()`, `.split()`, `.join()`, `.append()` |
| Conditional statements | `read_tornado_records()` and `analyze_exposure()` (if / elif / else), `to_number()`, `download_file()` |
| Loops | rows of the CSV files, cursors, tracks of the Monte Carlo, the list of maps in `make_maps()` |
| 10 or more arcpy tools and objects | 21 tools: Project, Pairwise Buffer, Dissolve, Generate Tessellation, Pairwise Clip, Tabulate Intersection, Neighborhood Summary Statistics, Hot Spots, Spatial Join, Mean Center, Statistics, Join Field, Select Layer By Location and others; `SpatialReference`, `Point`, `Array`, `Polyline`, `PointGeometry`, `Polygon`, `Describe`, `ListFields` |
| 5 or more other packages | `csv`, `datetime`, `math`, `os`, `sys`, `traceback`, `zipfile`, `numpy`, `matplotlib`, `requests` |
| Download of external content | `download_file()`, `download_all()` (requests, zipfile) |
| Iteration over a file and cursors | `csv.DictReader` in `read_tornado_records()` and `read_turbine_records()`; `csv.writer` in `write_csv()`; Search, Insert and Update cursors |
| try / except / finally | `analyze_exposure()`; also `download_all()` and `make_maps()` |
| Classes and functions with return | 6 classes (`ProjectPaths`, `Messenger`, `Toolbox` and the three tools) and 65 functions |
| Python toolbox, no hard-coded paths | `folder_parameter()`: the project folder starts as the folder of the `.pyt` file |
| Author, date, e-mail, overview | top of the file |
| Result objects of arcpy calls | for example `result = arcpy.management.GetCount(data)` in `count_rows()` |

The notebook `TornadoWindExposure.ipynb` adds the table join of the class tutorial (Export Table, Join Field, Alter Field, checked with an update cursor), Select and Export Features with a `FieldMappings` object, and the `arcpy.mp` module: maps, graduated colors, a definition query, labels set in the CIM, layouts with map surrounds, and PDF and PNG export.

`LLM_prompt_log.md` lists the prompts given to the LLM and what changed after each of them.
