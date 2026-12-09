# -*- coding: utf-8 -*-
# =============================================================================
# Author:   Muhammad Usama Aslam (usama98@iastate.edu), Iowa State University
# Date:     12/08/2026 (last modified)
# Course:   URP 5560 GIS Programming and Automation, final project
# Version:  Python 3.11 with arcpy (ArcGIS Pro 3.5). arcpy only comes with
#           ArcGIS Pro, so open this toolbox in ArcGIS Pro or run it with
#           ArcGIS Pro's Python (propy.bat TornadoWindExposure.pyt all).
# Overview: Tornado exposure of the U.S. wind turbine fleet (48 contiguous
#           states). The toolbox
#             1. downloads the NOAA Storm Prediction Center tornado records,
#                the U.S. Wind Turbine Database and the Census boundaries
#                (states, counties, places),
#             2. turns every tornado record into a damage swath (track line
#                buffered by half the reported path width),
#             3. maps the yearly chance that a point lies inside an EF2+
#                swath on a hexagon grid and tests it for hot spots,
#             4. counts the turbines that were inside a swath while they
#                were operating, and estimates the chance that each wind
#                farm is struck during a planning horizon (Monte Carlo),
#             5. writes summary tables, maps and charts.
#           Everything is stored beside this file (data/ and output/), so the
#           project folder can be moved anywhere.
# =============================================================================

import csv
import datetime
import math
import os
import sys
import traceback
import zipfile

import arcpy
import matplotlib
import numpy
import requests
from matplotlib import patheffects
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection
from matplotlib.collections import PathCollection
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Circle
from matplotlib.patches import Patch
from matplotlib.patches import Rectangle
from matplotlib.path import Path

# ---------------------------------------------------------------------------
# Settings (defaults of the tool parameters; change them here or in the dialog)

SPC_URL = "https://www.spc.noaa.gov/wcm/data/1950-2025_actual_tornadoes.csv"
USWTDB_URL = "https://energy.usgs.gov/uswtdb/assets/data/uswtdbCSV.zip"
STATES_URL = "https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip"
COUNTIES_URL = "https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_county_500k.zip"   # close-up map only
PLACES_URL = "https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_place_500k.zip"      # close-up map only

GDB_NAME = "TornadoWindExposure.gdb"

FIRST_YEAR = 1995        # start of the hazard period (Doppler radar era, path width = maximum width)
MIN_EF = 2               # weakest tornado counted as a damaging strike
HEX_KM2 = 2500           # hexagon size in square kilometers
SMOOTH_KM = 150          # neighborhood radius for smoothing and for the Monte Carlo relocation
HORIZON_YR = 25          # planning horizon of a wind farm in years
N_SIM = 5000             # Monte Carlo relocations of every track
SEED = 5560              # makes the Monte Carlo repeatable
FARM_BREAKS = [0.02, 0.10, 0.20, 0.30]   # classes of a wind farm's chance of a strike within the horizon

KM_PER_MILE = 1.609344
M_PER_YARD = 0.9144
MIN_WIDTH_M = 10.0       # records with a width of zero get this width
POINT_OFFSET_DEG = 0.0001  # length given to tracks that have no usable end point (about 8 m)

GCS_WKID = 4269          # NAD 1983 (USWTDB and Census coordinates)
ALBERS_WKID = 5070       # NAD 1983 Contiguous USA Albers (equal area, meters)

# study regions (state postal codes); every other state is "Rest of U.S."
REGIONS = {
    "Tornado Alley": ["TX", "OK", "KS", "NE", "SD", "IA"],
    "Dixie Alley": ["AR", "LA", "MS", "AL", "TN", "GA"],
    "Midwest": ["MN", "WI", "MI", "IL", "IN", "OH", "MO"],
}
OTHER_REGION = "Rest of U.S."
NOT_CONTIGUOUS = ["AK", "HI", "PR", "VI", "GU", "AS", "MP"]


# ---------------------------------------------------------------------------
# Small helper classes

class Messenger(object):
    """Stands in for the tool's messages object when the toolbox is run outside a tool dialog."""

    def addMessage(self, text):
        print(datetime.datetime.now().strftime("%H:%M:%S ") + str(text), flush=True)

    def addWarningMessage(self, text):
        print("WARNING: " + str(text), flush=True)

    def addErrorMessage(self, text):
        print("ERROR: " + str(text), flush=True)


class ProjectPaths(object):
    """Folders and geodatabase of the project, all found from one home folder."""

    def __init__(self, home):
        self.home = os.path.abspath(home)
        self.data = os.path.join(self.home, "data")
        self.output = os.path.join(self.home, "output")
        self.maps = os.path.join(self.output, "maps")
        self.tables = os.path.join(self.output, "tables")
        self.gdb = os.path.join(self.output, GDB_NAME)

    def make_folders(self):
        """Create the project folders that do not exist yet and return the new ones."""
        made = []
        for folder in (self.data, self.output, self.maps, self.tables):
            if not os.path.isdir(folder):
                os.makedirs(folder)
                made.append(folder)
        return made

    def fc(self, name):
        """Full path of a feature class or table in the project geodatabase."""
        return os.path.join(self.gdb, name)

    def find_data(self, ending, start=""):
        """First file below the data folder whose name starts and ends with the given text."""
        for folder, subfolders, files in os.walk(self.data):
            for name in sorted(files):
                if name.lower().endswith(ending.lower()) and name.lower().startswith(start.lower()):
                    return os.path.join(folder, name)
        raise IOError(f"No file like '{start}*{ending}' in {self.data}. Run the download tool first.")


# ---------------------------------------------------------------------------
# Python toolbox

class Toolbox(object):
    def __init__(self):
        """Define the toolbox (the name of the toolbox is the name of the .pyt file)."""
        self.label = "Tornado Wind Exposure"
        self.alias = "tornadowind"
        self.tools = [DownloadData, AnalyzeExposure, MakeMaps]


def folder_parameter():
    """Project folder parameter shared by the three tools (defaults to the toolbox folder)."""
    param = arcpy.Parameter(
        name="project_folder",
        displayName="Project Folder (data and output are stored here)",
        datatype="DEFolder",
        parameterType="Required",
        direction="Input")
    param.value = os.path.dirname(os.path.abspath(__file__))
    return param


class DownloadData(object):
    def __init__(self):
        self.label = "1 Download Data"
        self.description = ("Downloads the NOAA SPC tornado records, the U.S. Wind Turbine Database and the "
                            "Census Bureau boundaries (states, counties, places) into the data folder.")
        self.canRunInBackground = False

    def getParameterInfo(self):
        refresh = arcpy.Parameter(
            name="download_again",
            displayName="Download again when a file is already in the data folder",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input")
        refresh.value = False
        return [folder_parameter(), refresh]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        return

    def updateMessages(self, parameters):
        return

    def execute(self, parameters, messages):
        paths = ProjectPaths(parameters[0].valueAsText)
        download_all(paths, bool(parameters[1].value), messages)
        return


class AnalyzeExposure(object):
    def __init__(self):
        self.label = "2 Analyze Tornado Exposure"
        self.description = ("Builds tornado swaths, the hexagon hazard map with hot spots, the turbines "
                            "that were inside a swath, and the strike probability of every wind farm.")
        self.canRunInBackground = False

    def getParameterInfo(self):
        first_year = arcpy.Parameter(
            name="first_year", displayName="First Year of the Hazard Period",
            datatype="GPLong", parameterType="Required", direction="Input")
        first_year.value = FIRST_YEAR

        min_ef = arcpy.Parameter(
            name="min_ef", displayName="Weakest Tornado Counted as a Strike (EF scale)",
            datatype="GPLong", parameterType="Required", direction="Input")
        min_ef.filter.type = "ValueList"
        min_ef.filter.list = [0, 1, 2, 3, 4]
        min_ef.value = MIN_EF

        hex_km2 = arcpy.Parameter(
            name="hexagon_size", displayName="Hexagon Size (square kilometers)",
            datatype="GPDouble", parameterType="Required", direction="Input")
        hex_km2.value = HEX_KM2

        smooth_km = arcpy.Parameter(
            name="neighborhood_radius", displayName="Neighborhood Radius (kilometers)",
            datatype="GPDouble", parameterType="Required", direction="Input")
        smooth_km.value = SMOOTH_KM

        horizon = arcpy.Parameter(
            name="planning_horizon", displayName="Wind Farm Planning Horizon (years)",
            datatype="GPLong", parameterType="Required", direction="Input")
        horizon.value = HORIZON_YR

        n_sim = arcpy.Parameter(
            name="simulations", displayName="Monte Carlo Relocations per Tornado",
            datatype="GPLong", parameterType="Required", direction="Input")
        n_sim.value = N_SIM

        return [folder_parameter(), first_year, min_ef, hex_km2, smooth_km, horizon, n_sim]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        return

    def updateMessages(self, parameters):
        """Check the numbers before the tool runs."""
        first_year, hex_km2, smooth_km = parameters[1], parameters[3], parameters[4]
        this_year = datetime.date.today().year
        if first_year.value is not None and not 1950 <= first_year.value < this_year:
            first_year.setErrorMessage(f"The first year must be between 1950 and {this_year - 1}.")
        if hex_km2.value is not None and hex_km2.value < 100:
            hex_km2.setErrorMessage("Hexagons smaller than 100 square kilometers are too noisy.")
        if smooth_km.value is not None and smooth_km.value <= 0:
            smooth_km.setErrorMessage("The neighborhood radius must be greater than 0.")
        return

    def execute(self, parameters, messages):
        p = parameters
        paths = ProjectPaths(p[0].valueAsText)
        analyze_exposure(paths, int(p[1].value), int(p[2].value), float(p[3].value),
                         float(p[4].value), int(p[5].value), int(p[6].value), messages)
        return


class MakeMaps(object):
    def __init__(self):
        self.label = "3 Make Maps and Charts"
        self.description = ("Draws the study region, hazard, hot spot, encounter, wind farm and state maps and the "
                            "summary charts from the analysis results and saves them as PNG files.")
        self.canRunInBackground = False

    def getParameterInfo(self):
        dpi = arcpy.Parameter(
            name="resolution", displayName="Resolution (dots per inch)",
            datatype="GPLong", parameterType="Required", direction="Input")
        dpi.value = 300
        return [folder_parameter(), dpi]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        return

    def updateMessages(self, parameters):
        return

    def execute(self, parameters, messages):
        paths = ProjectPaths(parameters[0].valueAsText)
        make_maps(paths, int(parameters[1].value), messages)
        return


# ---------------------------------------------------------------------------
# Small functions

def region_of(state):
    """Study region of a state postal code."""
    for region, states in REGIONS.items():
        if state in states:
            return region
    return OTHER_REGION


def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in kilometers between two latitude/longitude points."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(a))


def in_contiguous_us(lat, lon):
    """True when a coordinate falls in the bounding box of the 48 contiguous states."""
    return 24.0 < lat < 50.0 and -125.5 < lon < -66.0


def to_number(text, missing=None):
    """Number stored in a table cell, or the missing value when the cell is empty."""
    text = text.strip()
    if text == "" or text.upper() in ("NA", "NAN", "NULL"):
        return missing
    return float(text)


def count_rows(data):
    """Number of rows in a feature class or table."""
    result = arcpy.management.GetCount(data)
    return int(result[0])


def find_field(data, start):
    """Name of the first field that starts with the given text (tool outputs name their own fields)."""
    for field in arcpy.ListFields(data):
        if field.name.lower().startswith(start.lower()):
            return field.name
    raise ValueError(f"No field starting with '{start}' in {data}")


def write_csv(path, header, rows):
    """Write rows to a CSV file and return how many were written."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        n = 0
        for row in rows:
            writer.writerow(row)
            n += 1
    return n


# ---------------------------------------------------------------------------
# Tool 1: download

def download_file(url, folder, again, messages):
    """Download one file (and unzip it) unless it is already there; return its path."""
    name = url.split("/")[-1]
    path = os.path.join(folder, name)
    if os.path.isfile(path) and os.path.getsize(path) > 0 and not again:
        messages.addMessage(f"Already in the data folder: {name}")
    else:
        messages.addMessage(f"Downloading {url}")
        response = requests.get(url, timeout=300, headers={"User-Agent": "Mozilla/5.0 (GIS class project)"})
        response.raise_for_status()
        with open(path, "wb") as f:
            f.write(response.content)
        messages.addMessage(f"  saved {name} ({len(response.content) / 1e6:.1f} MB)")
    if name.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            archive.extractall(folder)
    return path


def download_all(paths, again, messages):
    """Download the input datasets and return their paths."""
    paths.make_folders()
    sources = [("spc", SPC_URL), ("uswtdb", USWTDB_URL), ("census", STATES_URL),
               ("census", COUNTIES_URL), ("census", PLACES_URL)]
    saved = []
    for subfolder, url in sources:
        folder = os.path.join(paths.data, subfolder)
        os.makedirs(folder, exist_ok=True)
        try:
            saved.append(download_file(url, folder, again, messages))
        except requests.RequestException as err:
            # keep going: a copy from an earlier run may still be in the data folder
            messages.addWarningMessage(f"Could not download {url}: {err}")
    messages.addMessage(f"{len(saved)} of {len(sources)} datasets ready in {paths.data}")
    return saved


# ---------------------------------------------------------------------------
# Tool 2: analysis

def read_tornado_records(src_csv, messages):
    """Read the SPC table with the csv module and return one cleaned dictionary per tornado."""
    records = []
    skipped = 0
    as_point = {"no end point": 0, "end point too far for the path length": 0, "end = start": 0}
    with open(src_csv, newline="", encoding="utf-8") as f:
        for number, row in enumerate(csv.DictReader(f), start=1):
            state = row["st"].strip().upper()
            slat, slon = float(row["slat"]), float(row["slon"])
            if state in NOT_CONTIGUOUS or not in_contiguous_us(slat, slon):
                skipped += 1
                continue
            elat, elon = float(row["elat"]), float(row["elon"])
            length_km = float(row["len"]) * KM_PER_MILE
            width_m = max(float(row["wid"]) * M_PER_YARD, MIN_WIDTH_M)

            # an end point that is missing, or much farther away than the reported path
            # length (a typing error in the record), cannot be used to draw the track
            if not in_contiguous_us(elat, elon):
                reason = "no end point"
            elif haversine_km(slat, slon, elat, elon) > 2.0 * length_km + 10.0:
                reason = "end point too far for the path length"
            elif (elat, elon) == (slat, slon):
                reason = "end = start"
            else:
                reason = ""
            has_end = reason == ""
            if not has_end:
                elat, elon = slat, slon + POINT_OFFSET_DEG
                as_point[reason] += 1

            records.append({
                "TOR_ID": "T{:05d}".format(number),
                "SPC_OM": "{}-{}".format(row["yr"], row["om"].strip()),
                "TOR_YEAR": int(row["yr"]),
                "TOR_MONTH": int(row["mo"]),
                "TOR_DAY": int(row["dy"]),
                "TOR_STATE": state,
                "TOR_REGION": region_of(state),
                "EF": int(row["mag"]),          # -9 = unknown rating
                "INJURIES": int(float(row["inj"])),
                "FATALITIES": int(float(row["fat"])),
                "LEN_KM": round(length_km, 3),
                "WID_M": round(width_m, 1),
                "HALF_W_M": round(width_m / 2.0, 2),
                "IS_POINT": 0 if has_end else 1,
                "start": (slon, slat),
                "end": (elon, elat),
            })
    messages.addMessage(f"Tornado records: {len(records)} kept, {skipped} outside the 48 states")
    for reason, n in as_point.items():
        messages.addMessage(f"  drawn as a point ({reason}): {n}")
    return records


def read_turbine_records(src_csv, messages):
    """Read the U.S. Wind Turbine Database with the csv module and return cleaned dictionaries."""
    records = []
    skipped = 0
    filled = 0
    with open(src_csv, newline="", encoding="latin-1") as f:
        for row in csv.DictReader(f):
            state = row["t_state"].strip().upper()
            lon, lat = to_number(row["xlong"]), to_number(row["ylat"])
            offshore = to_number(row.get("t_offshore", "0"), 0)
            if state in NOT_CONTIGUOUS or offshore == 1 or lon is None or not in_contiguous_us(lat, lon):
                skipped += 1
                continue
            cap_kw = to_number(row["t_cap"])
            if cap_kw is None:
                # turbine rating unknown: use the project's mean rating when the project reports it
                p_cap, p_tnum = to_number(row["p_cap"]), to_number(row["p_tnum"])
                if p_cap and p_tnum:
                    cap_kw = p_cap * 1000.0 / p_tnum
                    filled += 1
                else:
                    cap_kw = 0.0
            p_year = to_number(row["p_year"])
            records.append({
                "CASE_ID": int(row["case_id"]),
                "T_STATE": state,
                "T_REGION": region_of(state),
                "T_COUNTY": row["t_county"].strip(),
                "PROJECT": row["p_name"].strip(),
                "P_YEAR": int(p_year) if p_year else None,
                "CAP_KW": round(cap_kw, 1),
                "HUB_M": to_number(row["t_hh"]),
                "ROTOR_M": to_number(row["t_rd"]),
                "xy": (lon, lat),
            })
    messages.addMessage(f"Turbine records: {len(records)} kept, {skipped} offshore or outside the 48 states, "
                        f"{filled} ratings filled from the project mean")
    return records


def records_to_features(records, out_fc, geometry_type, fields, sr, messages):
    """Create a feature class and fill it from the record dictionaries with an insert cursor."""
    folder, name = os.path.split(out_fc)
    result = arcpy.management.CreateFeatureclass(folder, name, geometry_type, spatial_reference=sr)
    arcpy.management.AddFields(result[0], fields)
    names = [field[0] for field in fields]
    with arcpy.da.InsertCursor(out_fc, ["SHAPE@"] + names) as cursor:
        for record in records:
            if geometry_type == "POLYLINE":
                ends = arcpy.Array([arcpy.Point(*record["start"]), arcpy.Point(*record["end"])])
                shape = arcpy.Polyline(ends, sr)
            else:
                shape = arcpy.PointGeometry(arcpy.Point(*record["xy"]), sr)
            cursor.insertRow([shape] + [record[n] for n in names])
    messages.addMessage(f"  {name}: {len(records)} features")
    return out_fc


def build_base_layers(paths, messages):
    """States, regions, tornado tracks and swaths, and turbine points in Albers equal area."""
    gcs = arcpy.SpatialReference(GCS_WKID)
    albers = arcpy.SpatialReference(ALBERS_WKID)

    # states of the contiguous U.S. with their study region
    arcpy.SetProgressorLabel("Preparing the state boundaries...")
    states_shp = paths.find_data("_us_state_500k.shp")
    not_in = ", ".join("'{}'".format(code) for code in NOT_CONTIGUOUS)
    state_layer = arcpy.management.MakeFeatureLayer(states_shp, "states_48", f"STUSPS NOT IN ({not_in})")
    states = arcpy.management.Project(state_layer, paths.fc("states"), albers)[0]
    arcpy.management.AddField(states, "REGION", "TEXT", field_length=16)
    with arcpy.da.UpdateCursor(states, ["STUSPS", "REGION"]) as cursor:
        for row in cursor:
            row[1] = region_of(row[0])
            cursor.updateRow(row)
    regions = arcpy.management.Dissolve(states, paths.fc("regions"), "REGION")[0]
    conus = arcpy.management.Dissolve(states, paths.fc("conus"))[0]
    messages.addMessage(f"States: {count_rows(states)}; regions: {count_rows(regions)}")

    # tornado tracks (lines) and swaths (track buffered by half the path width)
    arcpy.SetProgressorLabel("Building tornado tracks and swaths...")
    tornadoes = read_tornado_records(paths.find_data("actual_tornadoes.csv"), messages)
    track_fields = [["TOR_ID", "TEXT", "", 8], ["SPC_OM", "TEXT", "", 24], ["TOR_YEAR", "SHORT"],
                    ["TOR_MONTH", "SHORT"], ["TOR_DAY", "SHORT"], ["TOR_STATE", "TEXT", "", 2],
                    ["TOR_REGION", "TEXT", "", 16], ["EF", "SHORT"], ["INJURIES", "LONG"],
                    ["FATALITIES", "LONG"], ["LEN_KM", "DOUBLE"], ["WID_M", "DOUBLE"],
                    ["HALF_W_M", "DOUBLE"], ["IS_POINT", "SHORT"]]
    # (the Project tool cannot read the memory workspace, so the unprojected copy goes in the geodatabase)
    tracks_gcs = records_to_features(tornadoes, paths.fc("tmp_tracks_gcs"), "POLYLINE", track_fields, gcs, messages)
    tracks = arcpy.management.Project(tracks_gcs, paths.fc("tornado_tracks"), albers)[0]
    swaths = arcpy.analysis.PairwiseBuffer(tracks, paths.fc("tornado_swaths"), "HALF_W_M")[0]
    arcpy.management.AddField(swaths, "AREA_KM2", "DOUBLE")
    arcpy.management.CalculateField(swaths, "AREA_KM2", "!shape.area! / 1e6", "PYTHON3")
    arcpy.management.Delete(tracks_gcs)

    # wind turbines
    arcpy.SetProgressorLabel("Building the turbine points...")
    turbines_csv = paths.find_data(".csv", "uswtdb")
    turbine_records = read_turbine_records(turbines_csv, messages)
    turbine_fields = [["CASE_ID", "LONG"], ["T_STATE", "TEXT", "", 2], ["T_REGION", "TEXT", "", 16],
                      ["T_COUNTY", "TEXT", "", 60], ["PROJECT", "TEXT", "", 100], ["P_YEAR", "SHORT"],
                      ["CAP_KW", "DOUBLE"], ["HUB_M", "DOUBLE"], ["ROTOR_M", "DOUBLE"]]
    turbines_gcs = records_to_features(turbine_records, paths.fc("tmp_turbines_gcs"), "POINT",
                                       turbine_fields, gcs, messages)
    turbines = arcpy.management.Project(turbines_gcs, paths.fc("turbines"), albers)[0]
    arcpy.management.Delete(turbines_gcs)

    return {"states": states, "regions": regions, "conus": conus, "tracks": tracks,
            "swaths": swaths, "turbines": turbines, "database": os.path.basename(turbines_csv)}


def swath_area_by_zone(zones, zone_field, swath_layer):
    """Swath area in square kilometers and number of tornadoes in every zone (Tabulate Intersection).

    The tornado id is the class field, so two swaths that overlap are both counted."""
    table = arcpy.analysis.TabulateIntersection(zones, zone_field, swath_layer, r"memory\zone_swaths",
                                                "TOR_ID", out_units="SQUARE_KILOMETERS")[0]
    area, number = {}, {}
    with arcpy.da.SearchCursor(table, [zone_field, "AREA"]) as cursor:
        for zone, km2 in cursor:
            area[zone] = area.get(zone, 0.0) + km2
            number[zone] = number.get(zone, 0) + 1
    arcpy.management.Delete(table)
    return area, number


def hazard_hexagons(paths, layers, first_year, last_year, min_ef, hex_km2, smooth_km, messages):
    """Hexagon map of the yearly chance that a point lies inside a damaging swath, with hot spots."""
    albers = arcpy.SpatialReference(ALBERS_WKID)
    n_years = last_year - first_year + 1

    arcpy.SetProgressorLabel("Generating the hexagon grid...")
    extent = arcpy.Describe(layers["conus"]).extent
    grid = arcpy.management.GenerateTessellation(r"memory\hex_grid", extent, "HEXAGON",
                                                 f"{hex_km2} SquareKilometers", albers)[0]
    hazard = arcpy.analysis.PairwiseClip(grid, layers["conus"], paths.fc("hex_hazard"))[0]
    arcpy.management.Delete(grid)
    messages.addMessage(f"Hexagons of {hex_km2:g} sq km on land: {count_rows(hazard)}")

    # swath area and number of tornadoes in every hexagon
    arcpy.SetProgressorLabel("Intersecting swaths and hexagons...")
    period = f"TOR_YEAR >= {first_year} AND TOR_YEAR <= {last_year}"
    strong = arcpy.management.MakeFeatureLayer(layers["swaths"], "swaths_strong", f"{period} AND EF >= {min_ef}")
    any_ef1 = arcpy.management.MakeFeatureLayer(layers["swaths"], "swaths_ef1", f"{period} AND EF >= 1")
    swath_km2, n_strong = swath_area_by_zone(hazard, "GRID_ID", strong)
    n_ef1 = swath_area_by_zone(hazard, "GRID_ID", any_ef1)[1]
    arcpy.management.Delete(strong)
    arcpy.management.Delete(any_ef1)

    arcpy.management.AddFields(hazard, [["LAND_KM2", "DOUBLE"], ["SWATH_KM2", "DOUBLE"],
                                        ["N_STRONG", "LONG"], ["N_EF1", "LONG"], ["P_RAW", "DOUBLE"]])
    with arcpy.da.UpdateCursor(hazard, ["GRID_ID", "SHAPE@AREA", "LAND_KM2", "SWATH_KM2",
                                        "N_STRONG", "N_EF1", "P_RAW"]) as cursor:
        for row in cursor:
            land = row[1] / 1e6
            row[2] = land
            row[3] = swath_km2.get(row[0], 0.0)
            row[4] = n_strong.get(row[0], 0)
            row[5] = n_ef1.get(row[0], 0)
            row[6] = row[3] / land / n_years if land > 0 else 0.0
            cursor.updateRow(row)

    # smooth over the neighborhood: mean swath area / mean land area of the hexagons within the radius
    arcpy.SetProgressorLabel("Smoothing over the neighborhood...")
    oid = arcpy.Describe(hazard).OIDFieldName
    smooth = arcpy.stats.NeighborhoodSummaryStatistics(
        hazard, paths.fc("tmp_neighborhood"), ["SWATH_KM2", "LAND_KM2"], "MEAN", "INCLUDE_FOCAL",
        "IGNORE_NULLS", "DISTANCE_BAND", f"{smooth_km} Kilometers")[0]
    # the tool shortens the field names (SWATH_Mean, LAND__Mean) and adds the mean neighbor distance
    # (DIST_Mean), so the two mean fields are found by their start and ending
    mean_fields = [field.name for field in arcpy.ListFields(smooth)
                   if field.name.upper().endswith("_MEAN") and field.name.upper()[:4] in ("SWAT", "LAND")]
    if len(mean_fields) != 2:
        raise ValueError(f"Expected two neighborhood mean fields, found {mean_fields}")
    means = {row[0]: row[1:] for row in arcpy.da.SearchCursor(smooth, ["SOURCE_ID"] + mean_fields)}
    arcpy.management.Delete(smooth)
    arcpy.management.AddFields(hazard, [["P_STRIKE", "DOUBLE"], ["RETURN_YR", "DOUBLE"]])
    with arcpy.da.UpdateCursor(hazard, [oid, "P_RAW", "P_STRIKE", "RETURN_YR"]) as cursor:
        for row in cursor:
            mean_swath, mean_land = means.get(row[0], (None, None))
            if mean_swath is None or not mean_land:
                row[2] = row[1]        # no neighbors (a small island): keep its own value
            else:
                row[2] = mean_swath / mean_land / n_years
            row[3] = 1.0 / row[2] if row[2] > 0 else None
            cursor.updateRow(row)

    # hot spots of tornado counts (Getis-Ord Gi*)
    arcpy.SetProgressorLabel("Hot spot analysis...")
    hot = arcpy.stats.HotSpots(hazard, "N_EF1", paths.fc("tmp_hot_spots"), "FIXED_DISTANCE_BAND",
                               "EUCLIDEAN_DISTANCE", "NONE", smooth_km * 1000.0)[0]
    arcpy.management.JoinField(hazard, oid, hot, "SOURCE_ID", ["GiZScore", "GiPValue", "Gi_Bin"])
    arcpy.management.Delete(hot)

    values = [row[0] for row in arcpy.da.SearchCursor(hazard, ["P_STRIKE"])]
    messages.addMessage(f"Yearly EF{min_ef}+ strike probability {first_year}-{last_year}: "
                        f"highest hexagon 1 in {1 / max(values):,.0f} years")
    return hazard


def turbine_exposure(paths, layers, hazard, first_year, last_year, min_ef, messages):
    """Strike probability at every turbine and the turbines that were inside a swath while operating."""
    turbines = layers["turbines"]

    # yearly strike probability of the hexagon each turbine stands in
    arcpy.SetProgressorLabel("Joining the hazard to the turbines...")
    joined = arcpy.analysis.SpatialJoin(turbines, hazard, r"memory\turbine_hazard", "JOIN_ONE_TO_ONE",
                                        "KEEP_ALL", match_option="CLOSEST")[0]
    p_strike = {case_id: p for case_id, p in arcpy.da.SearchCursor(joined, ["CASE_ID", "P_STRIKE"])}
    arcpy.management.Delete(joined)

    # every turbine / swath pair where the turbine lies inside the swath
    arcpy.SetProgressorLabel("Finding turbines inside tornado swaths...")
    pairs = arcpy.analysis.SpatialJoin(turbines, layers["swaths"], paths.fc("turbine_swath_pairs"),
                                       "JOIN_ONE_TO_MANY", "KEEP_COMMON", match_option="WITHIN")[0]

    hits = {}          # turbine -> [number of swaths while operating, strongest EF]
    events = {}        # tornado -> details of the turbines it crossed
    fields = ["CASE_ID", "P_YEAR", "CAP_KW", "PROJECT", "T_STATE", "SHAPE@XY", "TOR_ID", "TOR_YEAR",
              "TOR_MONTH", "TOR_DAY", "TOR_STATE", "EF", "WID_M", "LEN_KM"]
    with arcpy.da.SearchCursor(pairs, fields) as cursor:
        for (case_id, p_year, cap_kw, project, t_state, xy, tor_id, year, month, day, tor_state,
             ef, wid_m, len_km) in cursor:
            if p_year is None or year < p_year:
                continue       # the turbine was not built yet (or its start year is unknown)
            turbine = hits.setdefault(case_id, [0, -9])
            turbine[0] += 1
            turbine[1] = max(turbine[1], ef)
            event = events.setdefault(tor_id, {"date": datetime.date(year, month, day), "state": tor_state,
                                               "ef": ef, "wid_m": wid_m, "len_km": len_km, "n": 0,
                                               "kw": 0.0, "x": [], "y": [], "projects": []})
            event["n"] += 1
            event["kw"] += cap_kw or 0.0
            event["x"].append(xy[0])
            event["y"].append(xy[1])
            if project not in event["projects"]:
                event["projects"].append(project)

    arcpy.management.AddFields(turbines, [["P_STRIKE", "DOUBLE"], ["N_HITS", "SHORT"], ["MAX_EF", "SHORT"]])
    with arcpy.da.UpdateCursor(turbines, ["CASE_ID", "P_STRIKE", "N_HITS", "MAX_EF"]) as cursor:
        for row in cursor:
            row[1] = p_strike.get(row[0], 0.0) or 0.0
            row[2], row[3] = hits.get(row[0], [0, None])
            cursor.updateRow(row)

    # one point per tornado that crossed operating turbines, placed at the middle of those turbines
    arcpy.SetProgressorLabel("Writing the tornado / turbine encounters...")
    folder, name = os.path.split(paths.fc("encounters"))
    encounters = arcpy.management.CreateFeatureclass(folder, name, "POINT",
                                                     spatial_reference=arcpy.SpatialReference(ALBERS_WKID))[0]
    arcpy.management.AddFields(encounters, [["TOR_ID", "TEXT", "", 8], ["TOR_DATE", "TEXT", "", 12],
                                            ["TOR_YEAR", "SHORT"], ["TOR_STATE", "TEXT", "", 2],
                                            ["EF", "SHORT"], ["N_TURBINES", "LONG"], ["MW", "DOUBLE"],
                                            ["PROJECTS", "TEXT", "", 250]])
    rows = []
    with arcpy.da.InsertCursor(encounters, ["SHAPE@XY", "TOR_ID", "TOR_DATE", "TOR_YEAR", "TOR_STATE",
                                            "EF", "N_TURBINES", "MW", "PROJECTS"]) as cursor:
        for tor_id in sorted(events, key=lambda key: events[key]["date"]):
            e = events[tor_id]
            center = (sum(e["x"]) / e["n"], sum(e["y"]) / e["n"])
            projects = "; ".join(e["projects"])[:250]
            date_text = e["date"].strftime("%d %b %Y")
            cursor.insertRow([center, tor_id, date_text, e["date"].year, e["state"], e["ef"], e["n"],
                              e["kw"] / 1000.0, projects])
            rows.append([tor_id, e["date"].isoformat(), e["state"], e["ef"], e["n"],
                         round(e["kw"] / 1000.0, 1), round(e["wid_m"]), round(e["len_km"], 1), projects])
    write_csv(os.path.join(paths.tables, "tornado_turbine_encounters.csv"),
              ["tor_id", "date", "state", "ef", "turbines_inside_swath", "mw_inside_swath",
               "path_width_m", "path_length_km", "projects"], rows)

    n_strong = sum(1 for e in events.values() if e["ef"] >= min_ef)
    messages.addMessage(f"Tornadoes that crossed operating turbines: {len(events)} "
                        f"({n_strong} rated EF{min_ef}+); turbines inside a swath: {len(hits)}")
    return events


def observed_and_expected(paths, layers, first_year, last_year, min_ef, messages):
    """Yearly count of turbines inside damaging swaths: recorded, and expected from the hazard map."""
    observed = {year: 0 for year in range(first_year, last_year + 1)}
    with arcpy.da.SearchCursor(layers["pairs"], ["P_YEAR", "TOR_YEAR", "EF"]) as cursor:
        for p_year, year, ef in cursor:
            if p_year is not None and year >= p_year and ef >= min_ef and year in observed:
                observed[year] += 1
    expected = {year: 0.0 for year in observed}
    operating = {year: 0 for year in observed}
    with arcpy.da.SearchCursor(layers["turbines"], ["P_YEAR", "P_STRIKE"]) as cursor:
        for p_year, p in cursor:
            if p_year is None:
                continue
            for year in range(max(p_year, first_year), last_year + 1):
                expected[year] += p
                operating[year] += 1
    rows = [[year, operating[year], observed[year], round(expected[year], 3)] for year in sorted(observed)]
    write_csv(os.path.join(paths.tables, "observed_vs_expected_by_year.csv"),
              ["year", "turbines_operating", "observed_turbines_in_swaths", "expected_turbines_in_swaths"], rows)
    total_observed, total_expected = sum(observed.values()), sum(expected.values())
    messages.addMessage(f"Turbines inside EF{min_ef}+ swaths {first_year}-{last_year}: "
                        f"{total_observed} recorded, {total_expected:.0f} expected from the hazard map")
    return total_observed, total_expected


def simulate_strikes(turbine_xy, turbine_farm, n_farms, tracks, radius_m, n_sim, seed):
    """Monte Carlo strike model (numpy).

    Every recorded track keeps its length, width and heading but is moved to a random place within
    radius_m of where it happened, n_sim times. A farm is struck in one trial when the moved swath
    covers at least one of its turbines. Returns the expected number of strikes of every farm and of
    every turbine over the period of the tornado record."""
    rng = numpy.random.default_rng(seed)
    farm_strikes = numpy.zeros(n_farms)
    turbine_strikes = numpy.zeros(len(turbine_xy))
    order = numpy.argsort(turbine_xy[:, 0])        # turbines sorted west to east for a quick search
    x_sorted = turbine_xy[order, 0]

    for x0, y0, x1, y1, half_w in tracks:
        mid_x, mid_y = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        length = math.hypot(x1 - x0, y1 - y0)
        if length > 0:
            ux, uy = (x1 - x0) / length, (y1 - y0) / length
        else:
            ux, uy = 1.0, 0.0
        reach = radius_m + length / 2.0 + half_w
        first, last = numpy.searchsorted(x_sorted, [mid_x - reach, mid_x + reach])
        if first == last:
            continue
        near = order[first:last]
        dx = turbine_xy[near, 0] - mid_x
        dy = turbine_xy[near, 1] - mid_y
        keep = dx * dx + dy * dy <= reach * reach
        if not keep.any():
            continue
        near, dx, dy = near[keep], dx[keep], dy[keep]
        along = dx * ux + dy * uy                  # turbine position along the track
        across = dy * ux - dx * uy                 # and to the side of it

        # random relocations, uniform inside a circle, sorted by their sideways shift
        shift_r = radius_m * numpy.sqrt(rng.random(n_sim))
        shift_a = 2.0 * math.pi * rng.random(n_sim)
        shift_along = shift_r * numpy.cos(shift_a)
        shift_across = shift_r * numpy.sin(shift_a)
        by_side = numpy.argsort(shift_across)
        shift_along, shift_across = shift_along[by_side], shift_across[by_side]

        # only relocations whose sideways shift puts the swath over a turbine can hit it
        lo = numpy.searchsorted(shift_across, across - half_w, "left")
        hi = numpy.searchsorted(shift_across, across + half_w, "right")
        n_candidates = hi - lo
        total = int(n_candidates.sum())
        if total == 0:
            continue
        turbine_index = numpy.repeat(numpy.arange(len(near)), n_candidates)
        starts = numpy.cumsum(n_candidates) - n_candidates
        trial = numpy.arange(total) - numpy.repeat(starts, n_candidates) + numpy.repeat(lo, n_candidates)
        d_along = numpy.abs(along[turbine_index] - shift_along[trial]) - length / 2.0
        d_along[d_along < 0] = 0.0
        d_across = across[turbine_index] - shift_across[trial]
        hit = d_along * d_along + d_across * d_across <= half_w * half_w
        if not hit.any():
            continue
        hit_turbine = near[turbine_index[hit]]
        numpy.add.at(turbine_strikes, hit_turbine, 1.0 / n_sim)
        # a farm counts once per trial, however many of its turbines are inside the swath
        farm_trial = numpy.unique(turbine_farm[hit_turbine].astype(numpy.int64) * n_sim + trial[hit])
        numpy.add.at(farm_strikes, farm_trial // n_sim, 1.0 / n_sim)

    return farm_strikes, turbine_strikes


def farm_exposure(paths, layers, first_year, last_year, min_ef, smooth_km, horizon, n_sim, messages):
    """Wind farm points with the chance of at least one damaging strike during the planning horizon."""
    turbines = layers["turbines"]
    n_years = last_year - first_year + 1

    # farm centers (Mean Center with the project name as case field) and farm totals
    arcpy.SetProgressorLabel("Building the wind farm points...")
    farms = arcpy.stats.MeanCenter(turbines, paths.fc("wind_farms"), None, "PROJECT")[0]
    totals = arcpy.analysis.Statistics(turbines, r"memory\farm_totals",
                                       [["CASE_ID", "COUNT"], ["CAP_KW", "SUM"], ["P_STRIKE", "MEAN"],
                                        ["P_YEAR", "MAX"], ["T_STATE", "FIRST"], ["T_REGION", "FIRST"]],
                                       "PROJECT")[0]
    arcpy.management.JoinField(farms, "PROJECT", totals, "PROJECT",
                               ["COUNT_CASE_ID", "SUM_CAP_KW", "MEAN_P_STRIKE", "MAX_P_YEAR",
                                "FIRST_T_STATE", "FIRST_T_REGION"])
    arcpy.management.Delete(totals)

    # arrays for the Monte Carlo
    data = arcpy.da.FeatureClassToNumPyArray(turbines, ["SHAPE@X", "SHAPE@Y", "PROJECT"])
    names = sorted(set(data["PROJECT"].tolist()))
    farm_number = {name: i for i, name in enumerate(names)}
    turbine_farm = numpy.array([farm_number[name] for name in data["PROJECT"].tolist()])
    turbine_xy = numpy.column_stack([data["SHAPE@X"], data["SHAPE@Y"]])
    tracks = []
    where = f"TOR_YEAR >= {first_year} AND TOR_YEAR <= {last_year} AND EF >= {min_ef}"
    with arcpy.da.SearchCursor(layers["tracks"], ["SHAPE@", "HALF_W_M"], where) as cursor:
        for shape, half_w in cursor:
            tracks.append((shape.firstPoint.X, shape.firstPoint.Y, shape.lastPoint.X, shape.lastPoint.Y, half_w))

    arcpy.SetProgressorLabel(f"Monte Carlo: {len(tracks)} tracks x {n_sim} relocations...")
    farm_strikes, turbine_strikes = simulate_strikes(turbine_xy, turbine_farm, len(names), tracks,
                                                     smooth_km * 1000.0, n_sim, SEED)
    farm_rate = farm_strikes / n_years               # strikes per year
    farm_chance = 1.0 - numpy.exp(-farm_rate * horizon)

    arcpy.management.AddFields(farms, [["STRIKE_RATE", "DOUBLE"], ["P_HORIZON", "DOUBLE"],
                                       ["MW", "DOUBLE"], ["TIMES_ONE", "DOUBLE"]])
    with arcpy.da.UpdateCursor(farms, ["PROJECT", "SUM_CAP_KW", "MEAN_P_STRIKE", "STRIKE_RATE",
                                       "P_HORIZON", "MW", "TIMES_ONE"]) as cursor:
        for row in cursor:
            i = farm_number[row[0]]
            row[3] = float(farm_rate[i])
            row[4] = float(farm_chance[i])
            row[5] = (row[1] or 0.0) / 1000.0
            # how many times more likely the farm is struck than one of its turbines
            row[6] = row[3] / row[2] if row[2] else None
            cursor.updateRow(row)

    mc_turbine = turbine_strikes.sum() / n_years
    hex_turbine = float(sum(row[0] for row in arcpy.da.SearchCursor(turbines, ["P_STRIKE"])))
    messages.addMessage(f"Wind farms: {len(names)}; expected turbine strikes per year: "
                        f"{mc_turbine:.2f} (Monte Carlo) vs {hex_turbine:.2f} (hexagon map)")
    return farms


def farm_table(paths, layers, horizon, large_mw=50.0):
    """Write the table of wind farms, most exposed first.

    Returns the typical number of times a large farm is more likely to be struck than one of its turbines."""
    fields = ["PROJECT", "FIRST_T_STATE", "FIRST_T_REGION", "COUNT_CASE_ID", "MW", "MAX_P_YEAR",
              "STRIKE_RATE", "P_HORIZON", "TIMES_ONE"]
    rows = []
    ratios = []
    with arcpy.da.SearchCursor(layers["farms"], fields, sql_clause=(None, "ORDER BY P_HORIZON DESC")) as cursor:
        for name, state, region, n_turbines, mw, newest, rate, chance, times in cursor:
            if mw is None or chance is None:
                continue
            rows.append([name, state, region, n_turbines, round(mw, 1), newest, round(rate, 6),
                         round(100.0 * chance, 2), round(times, 1) if times else ""])
            if mw >= large_mw and times:
                ratios.append(times)
    write_csv(os.path.join(paths.tables, "exposure_by_wind_farm.csv"),
              ["wind_farm", "state", "region", "turbines", "capacity_mw", "newest_turbine_year",
               "strikes_per_year", f"chance_{horizon}yr_pct", "times_one_turbine"], rows)
    return float(numpy.median(ratios)) if ratios else 0.0


def growth_table(paths, layers, first_year, last_year, messages):
    """Write the wind capacity online in every year, split by the chance that its wind farm is struck.

    The chance is today's (one hazard map, the farms as they stand now), so the table shows where the
    new capacity was built. Turbines without a year online are left out."""
    turbines = arcpy.da.FeatureClassToNumPyArray(layers["turbines"], ["PROJECT", "P_YEAR", "CAP_KW"],
                                                 null_value={"P_YEAR": 0, "CAP_KW": 0.0})
    chance = {name: value for name, value in arcpy.da.SearchCursor(layers["farms"], ["PROJECT", "P_HORIZON"])}
    classes = numpy.digitize([chance.get(name) or 0.0 for name in turbines["PROJECT"]], FARM_BREAKS)
    lows = [0.0] + FARM_BREAKS                      # lower limit of every class
    names = [f"mw_{100 * low:.0f}_to_{100 * high:.0f}pct" for low, high in zip(lows[:-1], lows[1:])]
    names.append(f"mw_{100 * lows[-1]:.0f}pct_or_more")
    rows = []
    for year in range(first_year, last_year + 1):
        online = (turbines["P_YEAR"] > 0) & (turbines["P_YEAR"] <= year)
        mw = [float(turbines["CAP_KW"][online & (classes == c)].sum()) / 1000.0 for c in range(len(lows))]
        high = sum(value for value, low in zip(mw, lows) if low >= 0.10)
        share = 100.0 * high / sum(mw) if sum(mw) > 0 else 0.0
        rows.append([year] + [round(value, 1) for value in mw] + [round(sum(mw), 1), round(share, 1)])
    write_csv(os.path.join(paths.tables, "capacity_by_year_and_chance.csv"),
              ["year"] + names + ["total_mw", "share_in_farms_10pct_or_more_pct"], rows)
    messages.addMessage(f"Share of the capacity in farms with a 10% or higher chance: {rows[0][-1]}% in "
                        f"{rows[0][0]}, {rows[-1][-1]}% in {rows[-1][0]}")
    return rows


def summary_tables(paths, layers, first_year, last_year, min_ef, horizon, totals, settings, messages):
    """Region and state tables, and the headline numbers used on the maps and the poster.

    settings is a dictionary of the other tool settings; they are saved with the headline numbers."""
    n_years = last_year - first_year + 1
    where = f"TOR_YEAR >= {first_year} AND TOR_YEAR <= {last_year} AND EF >= {min_ef}"
    strong = arcpy.management.MakeFeatureLayer(layers["swaths"], "swaths_strong", where)

    # hazard of each state and region: swath area inside it / its area / years (no smoothing)
    swath_km2, n_tornadoes = swath_area_by_zone(layers["states"], "STUSPS", strong)
    arcpy.management.Delete(strong)
    hazard = {}
    region_sums = {}
    with arcpy.da.SearchCursor(layers["states"], ["STUSPS", "REGION", "SHAPE@AREA"]) as cursor:
        for state, region, area in cursor:
            km2 = area / 1e6
            hazard[state] = (swath_km2.get(state, 0.0) / km2 / n_years, n_tornadoes.get(state, 0))
            sums = region_sums.setdefault(region, [0.0, 0.0, 0])
            sums[0] += swath_km2.get(state, 0.0)
            sums[1] += km2
            sums[2] += n_tornadoes.get(state, 0)     # a tornado that crossed a state line counts in both
    for region, (swath, km2, n) in region_sums.items():
        hazard[region] = (swath / km2 / n_years, n)

    # turbine and farm totals per region and state
    data = arcpy.da.FeatureClassToNumPyArray(layers["turbines"], ["T_STATE", "T_REGION", "CAP_KW", "P_STRIKE"])
    farms = arcpy.da.FeatureClassToNumPyArray(layers["farms"], ["FIRST_T_STATE", "FIRST_T_REGION", "MW", "P_HORIZON"],
                                              null_value=0)
    total_mw = data["CAP_KW"].sum() / 1000.0
    total_exposed = (data["CAP_KW"] * data["P_STRIKE"]).sum() / 1000.0     # MW inside swaths per year
    rows = {"region": [], "state": []}
    for key, field, farm_field in (("region", "T_REGION", "FIRST_T_REGION"), ("state", "T_STATE", "FIRST_T_STATE")):
        for name in sorted(set(data[field].tolist())):
            part = data[data[field] == name]
            farm_part = farms[farms[farm_field] == name]
            mw = part["CAP_KW"].sum() / 1000.0
            exposed = (part["CAP_KW"] * part["P_STRIKE"]).sum() / 1000.0
            farm_chance = (farm_part["P_HORIZON"] * farm_part["MW"]).sum() / farm_part["MW"].sum() \
                if farm_part["MW"].sum() > 0 else 0.0
            area_p, n_tornadoes = hazard.get(name, (0.0, 0))
            rows[key].append([name, len(part), round(mw, 1), round(100.0 * mw / total_mw, 2),
                              n_tornadoes, area_p, float(part["P_STRIKE"].mean()),
                              round(part["P_STRIKE"].sum() * 10.0, 3), round(exposed * 10.0, 2),
                              round(100.0 * exposed / total_exposed, 2), round(100.0 * farm_chance, 2)])
        rows[key].sort(key=lambda row: row[8], reverse=True)
        write_csv(os.path.join(paths.tables, f"exposure_by_{key}.csv"),
                  [key, "turbines", "capacity_mw", "share_of_capacity_pct", f"ef{min_ef}plus_tornadoes",
                   "area_strike_probability_per_year", "mean_turbine_strike_probability_per_year",
                   "expected_turbine_strikes_per_decade", "expected_mw_in_swaths_per_decade",
                   "share_of_expected_mw_pct", f"farm_chance_{horizon}yr_capacity_weighted_pct"], rows[key])

    big = farms[farms["P_HORIZON"] >= 0.10]
    large_farm_ratio = farm_table(paths, layers, horizon)
    numbers = [
        ["hazard_first_year", first_year], ["hazard_last_year", last_year], ["min_ef", min_ef],
        ["horizon_years", horizon],
        ["tornado_records", count_rows(layers["tracks"])],
        ["turbines", len(data)], ["capacity_gw", round(total_mw / 1000.0, 1)], ["wind_farms", len(farms)],
        ["mean_turbine_return_period_years", round(1.0 / data["P_STRIKE"].mean())],
        ["expected_turbine_strikes_per_year", round(float(data["P_STRIKE"].sum()), 2)],
        ["observed_turbines_in_strong_swaths", totals[0]],
        ["expected_turbines_in_strong_swaths", round(totals[1], 1)],
        ["share_of_capacity_in_farms_10pct_or_more", round(100.0 * big["MW"].sum() / farms["MW"].sum(), 1)],
        ["farms_10pct_or_more", len(big)],
        ["highest_farm_chance_pct", round(100.0 * float(farms["P_HORIZON"].max()), 1)],
        ["large_farm_times_one_turbine", round(large_farm_ratio, 1)],
    ]
    numbers += [[name, value] for name, value in settings.items()]
    write_csv(os.path.join(paths.tables, "key_numbers.csv"), ["name", "value"], numbers)
    for name, value in numbers:
        messages.addMessage(f"  {name}: {value}")
    return rows


def analyze_exposure(paths, first_year, min_ef, hex_km2, smooth_km, horizon, n_sim, messages):
    """Run the whole analysis and return the output geodatabase."""
    started = datetime.datetime.now()
    paths.make_folders()
    arcpy.env.overwriteOutput = True
    try:
        if not arcpy.Exists(paths.gdb):
            arcpy.management.CreateFileGDB(paths.output, GDB_NAME)
        arcpy.env.workspace = paths.gdb
        arcpy.env.outputCoordinateSystem = arcpy.SpatialReference(ALBERS_WKID)

        layers = build_base_layers(paths, messages)
        last_year = max(row[0] for row in arcpy.da.SearchCursor(layers["tracks"], ["TOR_YEAR"]))
        if last_year <= first_year:
            raise ValueError(f"The tornado record ends in {last_year}; choose an earlier first year.")
        elif last_year - first_year < 20:
            messages.addWarningMessage("Fewer than 20 years of tornadoes: the hazard map will be noisy.")
        else:
            messages.addMessage(f"Hazard period: {first_year}-{last_year} ({last_year - first_year + 1} years)")

        hazard = hazard_hexagons(paths, layers, first_year, last_year, min_ef, hex_km2, smooth_km, messages)
        turbine_exposure(paths, layers, hazard, first_year, last_year, min_ef, messages)
        layers["pairs"] = paths.fc("turbine_swath_pairs")
        totals = observed_and_expected(paths, layers, first_year, last_year, min_ef, messages)
        layers["farms"] = farm_exposure(paths, layers, first_year, last_year, min_ef, smooth_km,
                                        horizon, n_sim, messages)
        settings = {"hexagon_km2": hex_km2, "smooth_km": smooth_km, "simulations": n_sim}
        summary_tables(paths, layers, first_year, last_year, min_ef, horizon, totals, settings, messages)
        growth_table(paths, layers, first_year, last_year, messages)

        made = arcpy.ListFeatureClasses()
        messages.addMessage("Feature classes in the geodatabase: " + ", ".join(sorted(made)))
    except arcpy.ExecuteError:
        messages.addErrorMessage(arcpy.GetMessages(2))
        raise
    except Exception:
        messages.addErrorMessage(traceback.format_exc())
        raise
    finally:
        # memory workspace and layers are cleared whether the run worked or not
        arcpy.management.Delete("memory")
        arcpy.ResetProgressor()
        minutes = (datetime.datetime.now() - started).total_seconds() / 60.0
        messages.addMessage(f"Analysis finished after {minutes:.1f} minutes")
    return paths.gdb


# ---------------------------------------------------------------------------
# Tool 3: maps and charts
#
# Every map is drawn with matplotlib from the feature classes in the project
# geodatabase. The drawing uses the Albers coordinates (meters) as they are, so
# a map has one scale and its scale bar is true.

INK = "#231F20"            # text and outlines
MUTED = "#6B675B"          # secondary text and state borders
GRID = "#E4E1D6"           # chart grid lines
LAND = "#F3F1E8"           # land under point symbols
TOWN = "#CBC5AE"           # towns on the close-up map
CARDINAL = "#C8102E"       # Iowa State cardinal: tornado paths and exposure
GOLD = "#D69A00"           # Iowa State gold, darkened so that it shows on white
NAVY = "#14284B"           # wind turbines
HEAT = ["#FFF6D9", "#FBD979", "#F4A545", "#DD5B2C", "#A60F2D"]            # low to high hazard
FARM_COLORS = ["#D9D5C4", "#F6BE3A", "#EE7F2D", "#C8102E", "#6B0F22"]     # low to high chance
HOT_SPOT_COLORS = {-3: "#2F5F9E", -2: "#86A6D0", -1: "#C9D7EA", 0: "#EEECE4",
                   1: "#F5C6AE", 2: "#E47C5C", 3: "#B5121B"}
STATE_COLORS = ["#F3F1E8", "#F2C4C4", "#E07A80", "#C8102E", "#6B0F22"]    # low to high share of the exposure
FADED = "#CFC9B4"          # columns that are not highlighted
HAZARD_BREAKS = [5e-5, 2e-4, 5e-4, 1e-3]      # class limits of the yearly strike chance
STATE_BREAKS = [0.01, 0.05, 0.10, 0.20]       # class limits of a state's share of the U.S. exposure
FARM_PT2_PER_MW = 0.26                        # circle area (square points) of one megawatt on the farm map
REGION_LABEL_AT = {"Tornado Alley": (-101.6, 44.35), "Dixie Alley": (-86.9, 32.5),
                   "Midwest": (-90.3, 45.9)}  # longitude, latitude of the region names on the hazard map
REGION_COLORS = {"Tornado Alley": "#B5651D", "Midwest": "#00A087", "Dixie Alley": "#7B52AB"}    # region key map
REST_COLOR = "#E6E2D3"                        # states outside the study regions on the region key map
CLOSE_UP_AT = (-97.60, 35.33)                 # longitude, latitude where the method pictures zoom in (central Oklahoma)
HALO = [patheffects.withStroke(linewidth=3.0, foreground="white")]


def reproject(x, y, from_wkid, to_wkid):
    """Coordinates of a point in another coordinate system."""
    point = arcpy.PointGeometry(arcpy.Point(x, y), arcpy.SpatialReference(from_wkid))
    there = point.projectAs(arcpy.SpatialReference(to_wkid)).firstPoint
    return there.X, there.Y


def read_table(path):
    """Rows of a CSV table as a list of dictionaries."""
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_shapes(data, fields=(), where=None, tolerance=0.0, sr=None):
    """Outline of every feature as a matplotlib path, and the values of its fields, as two lists.

    tolerance (map units) simplifies the outlines of a national map; sr projects them on the fly."""
    outlines, values = [], []
    if data is None:
        return outlines, values
    with arcpy.da.SearchCursor(data, ["SHAPE@"] + list(fields), where, spatial_reference=sr) as cursor:
        for row in cursor:
            shape = row[0]
            if shape is not None and tolerance > 0:
                shape = shape.generalize(tolerance)
            if shape is None:
                continue
            vertices, codes = [], []
            for part in shape:
                ring = []
                for point in list(part) + [None]:      # None ends a ring (holes follow their outer ring)
                    if point is not None:
                        ring.append((point.X, point.Y))
                        continue
                    if len(ring) > 1:
                        vertices += ring
                        codes += [Path.MOVETO] + [Path.LINETO] * (len(ring) - 1)
                    ring = []
            if vertices:
                outlines.append(Path(vertices, codes))
                values.append(row[1:])
    return outlines, values


def window_polygon(window):
    """Rectangle polygon of a map window (xmin, ymin, xmax, ymax in map meters)."""
    xmin, ymin, xmax, ymax = window
    corners = [arcpy.Point(xmin, ymin), arcpy.Point(xmin, ymax), arcpy.Point(xmax, ymax), arcpy.Point(xmax, ymin)]
    return arcpy.Polygon(arcpy.Array(corners), arcpy.SpatialReference(ALBERS_WKID))


def layer_in_window(data, window, where=None):
    """Feature layer of the features that touch a map window (xmin, ymin, xmax, ymax); None if there are none."""
    name = "in_window_" + os.path.splitext(os.path.basename(data))[0]
    layer = arcpy.management.MakeFeatureLayer(data, name, where)[0]
    result = arcpy.management.SelectLayerByLocation(layer, "INTERSECT", window_polygon(window))
    if int(result[2]) == 0:        # a layer without a selection would hand back every feature
        return None
    return layer


def track_ends(data, where=None):
    """Start and end of every tornado track: one row per track with x0, y0, x1, y1."""
    points = arcpy.da.FeatureClassToNumPyArray(data, ["OID@", "SHAPE@X", "SHAPE@Y"], where,
                                               explode_to_points=True)
    xy = numpy.column_stack([points["SHAPE@X"], points["SHAPE@Y"]])
    first = numpy.unique(points["OID@"], return_index=True)[1]
    last = len(points) - 1 - numpy.unique(points["OID@"][::-1], return_index=True)[1]
    return numpy.hstack([xy[first], xy[last]])


def strong_tornadoes(numbers):
    """SQL filter for the tornadoes of the hazard period that count as damaging."""
    return (f"TOR_YEAR >= {numbers['hazard_first_year']:.0f} AND TOR_YEAR <= {numbers['hazard_last_year']:.0f} "
            f"AND EF >= {numbers['min_ef']:.0f}")


def window_around(x, y, width, size):
    """Map window of the given width (meters) around a point, shaped like a figure of the given size."""
    height = width * size[1] / size[0]
    return x - width / 2.0, y - height / 2.0, x + width / 2.0, y + height / 2.0


def start_map(size, window, title="", subtitle="", anchor=0.5, left_in=0.0):
    """New figure whose map shows at least the window (xmin, ymin, xmax, ymax in map meters).

    The window grows to fill the figure below the title, so the map keeps one scale; anchor says
    how much of the extra width goes to the left of the window (0 = none, 1 = all). left_in keeps
    a strip (inches) free on the left of the map for a legend."""
    fig = Figure(figsize=size, facecolor="white")
    FigureCanvasAgg(fig)
    title_in = (0.46 if title else 0.0) + (0.36 if subtitle else 0.0)
    ax = fig.add_axes([left_in / size[0], 0.0, 1.0 - left_in / size[0], 1.0 - title_in / size[1]])
    xmin, ymin, xmax, ymax = window
    paper = (size[0] - left_in) / (size[1] - title_in)  # width / height of the map on paper
    if (xmax - xmin) / (ymax - ymin) < paper:
        extra = (ymax - ymin) * paper - (xmax - xmin)
        xmin, xmax = xmin - extra * anchor, xmax + extra * (1.0 - anchor)
    else:
        extra = (xmax - xmin) / paper - (ymax - ymin)
        ymin, ymax = ymin - extra / 2.0, ymax + extra / 2.0
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)
    ax.set_aspect("equal")
    ax.axis("off")
    if title:
        fig.text(0.004, 1.0 - 0.06 / size[1], title, fontsize=21, fontweight="bold", color=INK, va="top")
    if subtitle:
        fig.text(0.004, 1.0 - 0.48 / size[1], subtitle, fontsize=14.5, color=MUTED, va="top")
    return fig, ax


def start_chart(size, title, subtitle="", left=0.9, right=0.3, bottom=0.55, top=1.0):
    """New figure with one chart; the margins around the plot are in inches."""
    fig = Figure(figsize=size, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_axes([left / size[0], bottom / size[1],
                       1.0 - (left + right) / size[0], 1.0 - (bottom + top) / size[1]])
    fig.text(0.008, 1.0 - 0.06 / size[1], title, fontsize=19, fontweight="bold", color=INK, va="top",
             linespacing=1.15)
    if subtitle:
        fig.text(0.008, 1.0 - 0.46 / size[1], subtitle, fontsize=14, color=MUTED, va="top")
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(MUTED)
    ax.tick_params(length=0, labelsize=14, colors=INK)
    ax.set_axisbelow(True)
    return fig, ax


def draw_shapes(ax, outlines, face="none", edge="none", width=0.5, alpha=None, zorder=1, style="solid"):
    """Add outlines to a map as one collection; face may be one color or one color per outline."""
    collection = PathCollection(outlines, facecolors=face, edgecolors=edge, linewidths=width, alpha=alpha,
                                zorder=zorder, linestyles=style)
    ax.add_collection(collection)
    return collection


def units_per_point(ax):
    """Map units (meters) covered by one typographic point (1/72 inch) on paper."""
    height_in = ax.get_position().height * ax.figure.get_figheight()
    return (ax.get_ylim()[1] - ax.get_ylim()[0]) / (height_in * 72.0)


def add_scale_bar(ax, x, y, km, text_size=11.0):
    """Scale bar in two halves with its left end at map position (x, y); the map units are meters."""
    half = km * 500.0
    em = text_size * units_per_point(ax)            # the text size in map units
    for i, color in enumerate([INK, "white"]):
        ax.add_patch(Rectangle((x + i * half, y), half, 0.42 * em, facecolor=color, edgecolor=INK,
                               linewidth=0.7, zorder=30, clip_on=False))
    labels = ["0", f"{km / 2:g}", f"{km:g}"]
    places = [x, x + half, x + 2 * half]
    labels.append("km")                             # the unit follows the last number
    places.append(x + 2 * half + (0.29 * len(labels[2]) + 0.3) * em)
    for i, (text, place) in enumerate(zip(labels, places)):
        ax.text(place, y + 0.75 * em, text, ha="left" if i == 3 else "center", va="bottom", fontsize=text_size,
                color=INK, zorder=30, path_effects=HALO)
    return places[-1]


def add_north_arrow(ax, x, y, length, text_size=12.0):
    """Arrow from map position (x, y) toward true north, which is not straight up in an Albers map."""
    lon, lat = reproject(x, y, ALBERS_WKID, GCS_WKID)
    north_x, north_y = reproject(lon, lat + 0.25, GCS_WKID, ALBERS_WKID)
    k = length / math.hypot(north_x - x, north_y - y)
    tip_x, tip_y = x + (north_x - x) * k, y + (north_y - y) * k
    ax.annotate("", xy=(tip_x, tip_y), xytext=(x, y), zorder=30, annotation_clip=False,
                arrowprops=dict(arrowstyle="-|>", color=INK, linewidth=1.4, shrinkA=0, shrinkB=0,
                                mutation_scale=text_size * 1.3))
    ax.text(x + (tip_x - x) * 1.3, y + (tip_y - y) * 1.3, "N", ha="center", va="center",
            fontsize=text_size, fontweight="bold", color=INK, zorder=30, path_effects=HALO)
    return tip_x, tip_y


def add_legend(ax, handles, title, anchor, text_size=12.5, corner="upper left", columns=1):
    """Legend box whose named corner sits at anchor (x, y as fractions of the map)."""
    legend = ax.legend(handles=handles, title=title, loc=corner, bbox_to_anchor=anchor, fontsize=text_size,
                       title_fontsize=text_size, frameon=True, facecolor="white", framealpha=0.92,
                       edgecolor="none", handlelength=1.4, labelspacing=0.5, borderpad=0.5, alignment="left",
                       ncol=columns, columnspacing=1.0)
    legend.set_zorder(40)
    legend.get_title().set_fontweight("bold")
    return legend


def swatches(colors, labels, edge=MUTED):
    """Legend patches for the classes of a map."""
    return [Patch(facecolor=color, edgecolor=edge, linewidth=0.4, label=label)
            for color, label in zip(colors, labels)]


def dot(color, label, size=6.0, edge="none", marker="o"):
    """Legend entry for a point symbol."""
    return Line2D([], [], linestyle="none", marker=marker, markersize=size, markerfacecolor=color,
                  markeredgecolor=edge, label=label)


def odds_labels(breaks):
    """Legend text of the yearly hazard classes, written as 1 in N (years)."""
    years = [round(1.0 / limit) for limit in breaks]
    labels = [f"less than 1 in {years[0]:,}"]
    for longer, shorter in zip(years[:-1], years[1:]):
        labels.append(f"1 in {longer:,} to 1 in {shorter:,}")
    labels.append(f"more than 1 in {years[-1]:,}")
    return labels


def percent_labels(breaks):
    """Legend text of classes whose limits are shares between 0 and 1."""
    labels = [f"under {breaks[0]:.0%}"]
    for low, high in zip(breaks[:-1], breaks[1:]):
        labels.append(f"{low:.0%} to {high:.0%}")
    labels.append(f"{breaks[-1]:.0%} or more")
    return labels


def draw_states(ax, base, face="none", edge=MUTED, width=0.45, zorder=2):
    """State outlines of the 48 contiguous states."""
    return draw_shapes(ax, base["states"][0], face=face, edge=edge, width=width, zorder=zorder)


def map_hazard(paths, base, numbers, size):
    """National map: yearly chance that a point lies inside a damaging swath, with every wind turbine."""
    ef = int(numbers["min_ef"])
    fig, ax = start_map(size, base["window"], "Where strong tornadoes and wind turbines overlap", anchor=0.02)
    outlines, values = base["hexagons"]
    chance = numpy.array([row[0] for row in values])
    classes = numpy.digitize(chance, HAZARD_BREAKS)
    draw_shapes(ax, outlines, face=[HEAT[c] for c in classes], edge="white", width=0.2, zorder=1)
    draw_states(ax, base)
    regions = [outline for outline, row in zip(*base["regions"]) if row[0] != OTHER_REGION]
    draw_shapes(ax, regions, edge=INK, width=1.7, zorder=3)
    turbines = base["turbines"]
    for dot_size, color in ((3.2, "white"), (1.1, NAVY)):      # a white rim keeps the dots visible on dark red
        ax.scatter(turbines["SHAPE@X"], turbines["SHAPE@Y"], s=dot_size, color=color, linewidths=0, zorder=5)
    for region, (lon, lat) in REGION_LABEL_AT.items():
        x, y = reproject(lon, lat, GCS_WKID, ALBERS_WKID)
        ax.text(x, y, region.upper(), fontsize=14, fontweight="bold", color=INK, ha="center", va="center",
                zorder=6, path_effects=HALO)

    handles = swatches(HEAT, odds_labels(HAZARD_BREAKS))
    handles.append(dot(NAVY, f"Wind turbine ({len(turbines):,})", size=4.5))
    handles.append(Patch(facecolor="none", edgecolor=INK, linewidth=1.7, label="Study region"))
    add_legend(ax, handles, f"Chance per year of\nan EF{ef}+ tornado path", (0.80, 0.56), text_size=14)
    xmin, ymin = ax.get_xlim()[0], ax.get_ylim()[0]
    add_scale_bar(ax, xmin + 130e3, ymin + 150e3, 500, text_size=13)
    add_north_arrow(ax, xmin + 130e3, ymin + 420e3, 230e3, text_size=14)
    return fig


def map_hot_spots(paths, base, numbers, size):
    """National map of the hot and cold spots of tornado counts (Getis-Ord Gi*)."""
    fig, ax = start_map(size, base["window"])
    outlines, values = base["hexagons"]
    colors = [HOT_SPOT_COLORS.get(row[2], HOT_SPOT_COLORS[0]) for row in values]
    draw_shapes(ax, outlines, face=colors, edge=colors, width=0.15, zorder=1)
    draw_states(ax, base, edge="white", width=0.3)
    handles = swatches([HOT_SPOT_COLORS[3], HOT_SPOT_COLORS[0], HOT_SPOT_COLORS[-3]],
                       ["hot spot", "not significant", "cold spot"], edge="none")
    add_legend(ax, handles, None, (0.0, 0.36), text_size=10)
    finish_picture(ax, 1000)
    return fig


def map_regions(paths, base, numbers, size):
    """Key map of the study regions; the states of every region are listed to the right of the map.

    The three region colors were checked to stay apart for readers with a color vision deficiency."""
    fig, ax = start_map(size, base["window"], anchor=0.0)
    outlines, values = base["states"]
    codes = [row[0] for row in values]
    colors = [REGION_COLORS.get(region_of(code), REST_COLOR) for code in codes]
    draw_shapes(ax, outlines, face=colors, edge="white", width=0.4, zorder=1)
    with arcpy.da.SearchCursor(paths.fc("states"), ["STUSPS", "SHAPE@"]) as cursor:
        for code, shape in cursor:
            if region_of(code) != OTHER_REGION:
                # the label point always lies inside the state (the centroid of Michigan lies in the lake)
                ax.text(shape.labelPoint.X, shape.labelPoint.Y, code, fontsize=6.5, fontweight="bold",
                        color="white", ha="center", va="center", zorder=3)

    # the list: one row per region, placed in points from the top of the strip that the map leaves free
    rest = [code for code in codes if region_of(code) == OTHER_REGION]
    rest_text = f"{len(rest) - 1} states and D.C." if "DC" in rest else f"{len(rest)} states"
    rows = [(region, ", ".join(REGIONS[region]), color) for region, color in REGION_COLORS.items()]
    rows.append((OTHER_REGION, rest_text, REST_COLOR))
    pt_x, pt_y = 1.0 / (72.0 * size[0]), 1.0 / (72.0 * size[1])      # one point as a share of the picture
    left = (base["window"][2] - ax.get_xlim()[0]) / (ax.get_xlim()[1] - ax.get_xlim()[0]) + 8 * pt_x
    ax.text(left, 1.0 - 3 * pt_y, "Study regions", transform=ax.transAxes, fontsize=14, fontweight="bold",
            color=INK, va="top")
    for i, (region, states, color) in enumerate(rows):
        top = 1.0 - (27 + 30 * i) * pt_y
        ax.add_patch(Rectangle((left, top - 11 * pt_y), 11 * pt_x, 11 * pt_y, transform=ax.transAxes,
                               facecolor=color, edgecolor=MUTED, linewidth=0.4, zorder=40))
        ax.text(left + 17 * pt_x, top + 1 * pt_y, region, transform=ax.transAxes, fontsize=12, fontweight="bold",
                color=INK, va="top")
        ax.text(left + 17 * pt_x, top - 14 * pt_y, states, transform=ax.transAxes, fontsize=11.5, color=INK,
                va="top")

    inch = 72.0 * units_per_point(ax)               # one inch on paper in map units
    xmin, ymin = ax.get_xlim()[0], ax.get_ylim()[0]
    add_scale_bar(ax, xmin + 0.06 * inch, ymin + 0.06 * inch, 1000, text_size=9.5)
    add_north_arrow(ax, xmin + 0.16 * inch, ymin + 0.36 * inch, 0.20 * inch, text_size=9.5)
    return fig


def map_farms(paths, base, numbers, size):
    """National map of the wind farms (circle area = capacity, color = chance of a strike) and the encounters."""
    horizon, ef = int(numbers["horizon_years"]), int(numbers["min_ef"])
    fig, ax = start_map(size, base["window"], f"Wind farms: chance of an EF{ef}+ tornado strike in {horizon} years",
                        anchor=0.02)
    draw_states(ax, base, face=LAND, edge="white", width=0.7, zorder=1)
    farms = numpy.sort(base["farms"], order="P_HORIZON")        # the highest chance is drawn last, on top
    classes = numpy.digitize(farms["P_HORIZON"], FARM_BREAKS)
    ax.scatter(farms["SHAPE@X"], farms["SHAPE@Y"], s=2.5 + farms["MW"] * FARM_PT2_PER_MW,
               c=[FARM_COLORS[c] for c in classes], edgecolors=["#A8A493" if c == 0 else "white" for c in classes],
               linewidths=0.35, zorder=3)
    hits = arcpy.da.FeatureClassToNumPyArray(paths.fc("encounters"), ["SHAPE@X", "SHAPE@Y", "TOR_YEAR"])
    ax.scatter(hits["SHAPE@X"], hits["SHAPE@Y"], marker="x", s=34, color=INK, linewidths=1.2, zorder=4)

    handles = swatches(FARM_COLORS, percent_labels(FARM_BREAKS))
    for megawatts in (100, 500, 1000):
        handles.append(dot("#B9B5A5", f"{megawatts:,} MW", size=math.sqrt(2.5 + megawatts * FARM_PT2_PER_MW)))
    handles.append(dot(INK, f"Tornado hit turbines ({len(hits)})", size=6.5, edge=INK, marker="x"))
    add_legend(ax, handles, None, (0.735, 0.97), text_size=13.5)
    xmin, ymin = ax.get_xlim()[0], ax.get_ylim()[0]
    add_scale_bar(ax, xmin + 120e3, ymin + 130e3, 500, text_size=12.5)
    add_north_arrow(ax, xmin + 120e3, ymin + 470e3, 260e3, text_size=14)
    return fig


def pick_encounter(paths, order):
    """First tornado / turbine encounter in the given SQL order, as a dictionary."""
    fields = ["TOR_ID", "TOR_DATE", "TOR_YEAR", "TOR_STATE", "EF", "N_TURBINES", "MW", "PROJECTS"]
    with arcpy.da.SearchCursor(paths.fc("encounters"), fields, sql_clause=(None, "ORDER BY " + order)) as cursor:
        for row in cursor:
            return dict(zip(fields, row))
    raise ValueError("No tornado crossed an operating turbine, so there is nothing to draw.")


def encounter_window(paths, event, margin_m):
    """Turbines that stood inside the swath of one tornado, and a map window around them."""
    where = f"TOR_ID = '{event['TOR_ID']}' AND P_YEAR <= {event['TOR_YEAR']}"
    hits = arcpy.da.FeatureClassToNumPyArray(paths.fc("turbine_swath_pairs"), ["SHAPE@X", "SHAPE@Y"], where)
    window = (hits["SHAPE@X"].min() - margin_m, hits["SHAPE@Y"].min() - margin_m,
              hits["SHAPE@X"].max() + margin_m, hits["SHAPE@Y"].max() + margin_m)
    return hits, window


def draw_encounter(ax, paths, base, event, hits, dot_sizes):
    """Swath and track of one tornado, the turbines standing that year and the turbines inside the swath."""
    where = f"TOR_ID = '{event['TOR_ID']}'"
    swath = read_shapes(paths.fc("tornado_swaths"), where=where)[0]
    draw_shapes(ax, swath, face=CARDINAL, alpha=0.28, zorder=3)
    draw_shapes(ax, swath, edge=CARDINAL, width=1.0, zorder=4)
    draw_shapes(ax, read_shapes(paths.fc("tornado_tracks"), where=where)[0], edge=CARDINAL, width=1.0,
                zorder=4, style="dashed")
    turbines = base["turbines"]
    standing = turbines[(turbines["P_YEAR"] > 0) & (turbines["P_YEAR"] <= event["TOR_YEAR"])]
    ax.scatter(standing["SHAPE@X"], standing["SHAPE@Y"], s=dot_sizes[0], color=NAVY, edgecolors="white",
               linewidths=0.4, zorder=5)
    ax.scatter(hits["SHAPE@X"], hits["SHAPE@Y"], s=dot_sizes[1], color=CARDINAL, edgecolors=INK,
               linewidths=0.9, zorder=6)
    return len(standing)


def map_case_study(paths, base, numbers, size):
    """Close-up of the strongest tornado that crossed operating turbines, with counties and towns."""
    event = pick_encounter(paths, "EF DESC, N_TURBINES DESC")
    hits, window = encounter_window(paths, event, 9500.0)
    state = {row[0]: row[1] for row in base["states"][1]}[event["TOR_STATE"]]
    where = f"TOR_ID = '{event['TOR_ID']}'"
    panel_in = 2.8                                  # strip left of the map for the legend and the locator map
    fig, ax = start_map(size, window, f"{event['TOR_DATE']}: an EF{event['EF']} tornado crosses a wind farm in {state}",
                        left_in=panel_in)
    window = ax.get_xlim()[0], ax.get_ylim()[0], ax.get_xlim()[1], ax.get_ylim()[1]
    span, rise = window[2] - window[0], window[3] - window[1]
    albers = arcpy.SpatialReference(ALBERS_WKID)
    ax.add_patch(Rectangle(window[:2], span, rise, facecolor=LAND, zorder=0))
    try:
        towns = read_shapes(layer_in_window(paths.find_data("_us_place_500k.shp"), window), ["NAME", "SHAPE@XY"],
                            sr=albers)
        counties = read_shapes(layer_in_window(paths.find_data("_us_county_500k.shp"), window), sr=albers)
    except IOError:
        towns, counties = ([], []), ([], [])        # the close-up still works without the Census extras
    draw_shapes(ax, towns[0], face=TOWN, edge="none", zorder=1)
    draw_shapes(ax, counties[0], edge="white", width=2.4, zorder=2)
    draw_shapes(ax, counties[0], edge=MUTED, width=0.8, zorder=2)
    for name, (x, y) in towns[1]:
        if window[0] + 0.03 * span < x < window[2] - 0.03 * span and window[1] + 0.03 * rise < y < window[3] - 0.03 * rise:
            ax.text(x, y, name, fontsize=13.5, fontstyle="italic", color=INK, ha="center", va="center",
                    zorder=7, path_effects=HALO)
    draw_encounter(ax, paths, base, event, hits, (30, 78))

    # legend, scale bar, north arrow and locator map of the state in the strip left of the map
    inch = 72.0 * units_per_point(ax)               # one inch on paper in map units
    add_scale_bar(ax, window[0] - (panel_in - 0.15) * inch, window[1] + 0.47 * rise, 10, text_size=12.5)
    add_north_arrow(ax, window[0] - 0.55 * inch, window[1] + 0.44 * rise, 0.42 * inch, text_size=13)
    handles = [Patch(facecolor=CARDINAL, alpha=0.28, edgecolor=CARDINAL,
                     label=f"EF{event['EF']} damage path"),
               dot(CARDINAL, f"Turbine in the path ({len(hits)})", size=8.5, edge=INK),
               dot(NAVY, "Other wind turbine", size=6.0, edge="white"),
               Patch(facecolor=TOWN, edgecolor="none", label="Town"),
               Line2D([], [], color=MUTED, linewidth=0.9, label="County line")]
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.0, ax.get_position().y1), fontsize=13,
               frameon=False, handlelength=1.4, labelspacing=0.55, borderpad=0.2)
    outline = [path for path, row in zip(*base["states"]) if row[0] == event["TOR_STATE"]]
    frame = outline[0].get_extents()
    inset_in = panel_in - 0.3
    inset = fig.add_axes([0.1 / size[0], 0.05 / size[1], inset_in / size[0],
                          inset_in * (frame.height + 50e3) / (frame.width + 50e3) / size[1]])
    draw_shapes(inset, outline, face=LAND, edge=INK, width=0.9)
    draw_shapes(inset, read_shapes(paths.fc("tornado_tracks"), where=where)[0], edge=CARDINAL, width=2.2)
    inset.add_patch(Rectangle(window[:2], span, rise, facecolor="none", edgecolor=INK, linewidth=1.1))
    inset.set_xlim(frame.x0 - 25e3, frame.x1 + 25e3)
    inset.set_ylim(frame.y0 - 25e3, frame.y1 + 25e3)
    inset.set_aspect("equal")
    inset.axis("off")
    inset.text(0.5, 0.62, state, transform=inset.transAxes, fontsize=12, color=MUTED, ha="center", va="center")
    return fig


def chart_regions(paths, base, numbers, size):
    """Paired bars: share of the wind capacity and share of the expected exposure in every study region."""
    rows = read_table(os.path.join(paths.tables, "exposure_by_region.csv"))
    rows.sort(key=lambda row: float(row["share_of_capacity_pct"]))      # bars are drawn from the bottom up
    fig, ax = start_chart(size, "Exposure follows the turbines", left=1.75, right=0.2, bottom=0.5, top=0.62)
    series = [("share_of_capacity_pct", "Share of U.S. wind capacity", GOLD, 0.2),
              ("share_of_expected_mw_pct", "Share of U.S. exposure", CARDINAL, -0.2)]
    for field, label, color, shift in series:
        shares = [float(row[field]) for row in rows]
        positions = numpy.arange(len(rows)) + shift
        ax.barh(positions, shares, height=0.36, color=color, label=label)
        for position, share in zip(positions, shares):
            text = f"{share:.0f}%" if share >= 10 else f"{share:.1f}%"
            ax.text(share + 1.0, position, text, va="center", fontsize=14.5, color=INK)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([row["region"] for row in rows], fontsize=15.5)
    ax.set_xlim(0, 86)
    ax.set_xticks([0, 20, 40, 60, 80])
    ax.set_xticklabels(["0", "20%", "40%", "60%", "80%"])
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.spines["bottom"].set_visible(False)
    ax.legend(loc="lower right", frameon=False, fontsize=14, handlelength=1.2, borderaxespad=0.2)
    return fig


def chart_check(paths, base, numbers, size):
    """Columns and a line: turbines recorded inside damaging swaths each year against the expected number."""
    rows = read_table(os.path.join(paths.tables, "observed_vs_expected_by_year.csv"))[-21:]
    years = [int(row["year"]) for row in rows]
    recorded = [int(row["observed_turbines_in_swaths"]) for row in rows]
    expected = [float(row["expected_turbines_in_swaths"]) for row in rows]
    ef = int(numbers["min_ef"])
    fig, ax = start_chart(size, f"Turbines inside EF{ef}+ paths, by year", left=0.6, right=0.2, top=0.88)
    # the legend gives the average per year of the years shown, so it reads against the axis
    ax.bar(years, recorded, width=0.62, color=CARDINAL, label=f"Recorded (avg. {sum(recorded) / len(years):.1f}/yr)")
    ax.plot(years, expected, color=GOLD, linewidth=2.6, marker="o", markersize=6.5, markerfacecolor=GOLD,
            markeredgecolor="white", markeredgewidth=1.1, label=f"Expected (avg. {sum(expected) / len(years):.1f}/yr)")

    # name the tornado behind each of the three tallest columns
    state_names = {row[0]: row[1] for row in base["states"][1]}
    events = [row for row in read_table(os.path.join(paths.tables, "tornado_turbine_encounters.csv"))
              if int(row["ef"]) >= ef]
    for count, year in sorted(zip(recorded, years), reverse=True)[:3]:
        in_year = [row for row in events if row["date"].startswith(str(year))]
        biggest = max(in_year, key=lambda row: int(row["turbines_inside_swath"]))
        ax.text(year, count + 0.8, f"{state_names[biggest['state']]}\nEF{biggest['ef']}", fontsize=13,
                color=INK, ha="center", va="bottom", linespacing=1.15)
    ax.set_ylim(0, max(recorded) * 1.22)
    ax.set_xlim(years[0] - 0.7, years[-1] + 0.7)
    ax.set_xticks([year for year in years if year % 5 == 0])
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    # the legend sits in one row above the plot, clear of the columns and their labels
    ax.legend(loc="lower left", bbox_to_anchor=(-0.02, 1.0), ncol=2, frameon=False, fontsize=14, handlelength=1.3,
              borderaxespad=0.15, columnspacing=1.6)
    return fig


def map_states(paths, base, numbers, size):
    """National map: share of the U.S. exposure (capacity expected inside damaging swaths) in every state."""
    shares = {row["state"]: float(row["share_of_expected_mw_pct"]) / 100.0
              for row in read_table(os.path.join(paths.tables, "exposure_by_state.csv"))}
    fig, ax = start_map(size, base["window"], "Share of U.S. exposure, by state")
    outlines, values = base["states"]
    classes = numpy.digitize([shares.get(row[0], 0.0) for row in values], STATE_BREAKS)
    draw_shapes(ax, outlines, face=[STATE_COLORS[c] for c in classes], edge="white", width=0.6, zorder=1)

    # the five states with the largest share get their code and share
    leaders = sorted(shares, key=shares.get, reverse=True)[:5]
    with arcpy.da.SearchCursor(paths.fc("states"), ["STUSPS", "SHAPE@"]) as cursor:
        for code, shape in cursor:
            if code in leaders:
                dark = numpy.digitize(shares[code], STATE_BREAKS) >= 3
                ax.text(shape.labelPoint.X, shape.labelPoint.Y, f"{code}\n{shares[code]:.0%}", fontsize=12.5,
                        fontweight="bold", color="white" if dark else INK, ha="center", va="center",
                        linespacing=1.0, zorder=4, path_effects=[] if dark else HALO)

    limits = [f"{100 * value:.0f}" for value in STATE_BREAKS]
    labels = [f"under {limits[0]}%"] + [f"{low}–{high}%" for low, high in zip(limits[:-1], limits[1:])]
    labels.append(f"{limits[-1]}%+")
    add_legend(ax, swatches(STATE_COLORS, labels), None, (0.5, 1.0), text_size=12, corner="upper center",
               columns=len(labels))
    inch = 72.0 * units_per_point(ax)               # one inch on paper in map units
    xmin, ymin = ax.get_xlim()[0], ax.get_ylim()[0]
    add_scale_bar(ax, xmin + 0.12 * inch, ymin + 0.10 * inch, 1000, text_size=11)
    add_north_arrow(ax, xmin + 0.25 * inch, ymin + 0.62 * inch, 0.36 * inch, text_size=12)
    return fig


def chart_growth(paths, base, numbers, size):
    """Stacked columns every five years: wind capacity online, split at a 10% chance of a strike."""
    rows = {int(row["year"]): row for row in read_table(os.path.join(paths.tables, "capacity_by_year_and_chance.csv"))}
    last = max(rows)
    years = [year for year in range(last - 20, last + 1, 5) if year in rows]
    total = numpy.array([float(rows[year]["total_mw"]) for year in years]) / 1000.0
    share = numpy.array([float(rows[year]["share_in_farms_10pct_or_more_pct"]) for year in years])
    high = total * share / 100.0
    fig, ax = start_chart(size, "Wind capacity online (GW)", left=0.7, right=0.2, top=1.0)
    fig.text(0.008, 1.0 - 0.50 / size[1],
             f"Share at 10%+ chance: {share[0]:.0f}% in {years[0]}  →  {share[-1]:.0f}% in {years[-1]}",
             fontsize=15, fontweight="bold", color=INK, va="top")
    # the exposed part stands on the baseline, so its growth reads directly
    ax.bar(years, high, width=3.3, color=CARDINAL, edgecolor="white", linewidth=1.2,
           label=f"10%+ chance of a strike in {numbers['horizon_years']:.0f} years")
    ax.bar(years, total - high, bottom=high, width=3.3, color=FARM_COLORS[0], edgecolor="white", linewidth=1.2,
           label="under 10%")
    ax.set_xticks(years)
    ax.set_ylim(0, total.max() * 1.08)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    # an opaque white legend box keeps the gridlines from running through its text
    ax.legend(loc="upper left", bbox_to_anchor=(0.0, 1.0), frameon=True, facecolor="white", edgecolor="none",
              framealpha=1.0, fontsize=14, handlelength=1.2)
    return fig


def chart_months(paths, base, numbers, size):
    """Columns: tornadoes whose swath crossed operating turbines, by month of the year."""
    counts = numpy.zeros(12, dtype=int)
    for row in read_table(os.path.join(paths.tables, "tornado_turbine_encounters.csv")):
        counts[int(row["date"][5:7]) - 1] += 1                # dates are written as YYYY-MM-DD
    spring = [2, 3, 4]                                         # March, April and May
    fig, ax = start_chart(size, "Tornadoes that hit\nturbines, by month", left=0.5, right=0.1, top=0.82)
    ax.bar(range(12), counts, width=0.72, color=[CARDINAL if month in spring else FADED for month in range(12)])
    ax.text(3, counts[spring].max() + 0.6, f"{counts[spring].sum() / counts.sum():.0%}\nin Mar–May",
            ha="center", va="bottom", fontsize=15, fontweight="bold", color=INK, linespacing=1.1)
    ax.set_xticks(range(12))
    ax.set_xticklabels(list("JFMAMJJASOND"))
    ax.set_ylim(0, counts.max() * 1.25)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    return fig


def finish_picture(ax, km):
    """Scale bar and north arrow in the lower right corner of a small method picture."""
    inch = 72.0 * units_per_point(ax)               # one inch on paper in map units
    right, bottom = ax.get_xlim()[1], ax.get_ylim()[0]
    ax.add_patch(Rectangle((right - km * 1000.0 - 0.80 * inch, bottom), km * 1000.0 + 0.80 * inch, 0.40 * inch,
                           facecolor="white", alpha=0.8, zorder=29))
    add_scale_bar(ax, right - km * 1000.0 - 0.72 * inch, bottom + 0.07 * inch, km, text_size=9.5)
    add_north_arrow(ax, right - 0.13 * inch, bottom + 0.06 * inch, 0.20 * inch, text_size=9.5)
    return ax


def picture_data(paths, base, numbers, size):
    """Method picture 1: every tornado track and every wind turbine."""
    fig, ax = start_map(size, base["window"])
    draw_states(ax, base, face=LAND, edge="white", width=0.4, zorder=1)
    ends = track_ends(paths.fc("tornado_tracks"))
    ax.add_collection(LineCollection(ends.reshape(-1, 2, 2), colors=CARDINAL, linewidths=0.3, alpha=0.45, zorder=2))
    turbines = base["turbines"]
    ax.scatter(turbines["SHAPE@X"], turbines["SHAPE@Y"], s=0.35, color=NAVY, linewidths=0, zorder=3)
    handles = [Line2D([], [], color=CARDINAL, linewidth=1.2, label="tornado track"), dot(NAVY, "wind turbine", 3.5)]
    add_legend(ax, handles, None, (0.0, 0.27), text_size=10)
    finish_picture(ax, 1000)
    return fig


def picture_swaths(paths, base, numbers, size):
    """Method picture 2: track lines buffered into damage swaths (close-up)."""
    x, y = reproject(CLOSE_UP_AT[0], CLOSE_UP_AT[1], GCS_WKID, ALBERS_WKID)
    fig, ax = start_map(size, window_around(x, y, 75e3, size))
    window = ax.get_xlim()[0], ax.get_ylim()[0], ax.get_xlim()[1], ax.get_ylim()[1]
    ax.add_patch(Rectangle(window[:2], window[2] - window[0], window[3] - window[1], facecolor=LAND, zorder=0))
    outlines, values = read_shapes(layer_in_window(paths.fc("tornado_swaths"), window), ["EF"])
    colors = [CARDINAL if row[0] >= numbers["min_ef"] else GOLD for row in values]
    draw_shapes(ax, outlines, face=colors, alpha=0.6, zorder=2)
    draw_shapes(ax, read_shapes(layer_in_window(paths.fc("tornado_tracks"), window))[0], edge=INK, width=0.45,
                zorder=3)
    handles = swatches([CARDINAL, GOLD], [f"EF{numbers['min_ef']:.0f}+ path", "weaker"], edge="none")
    handles.append(Line2D([], [], color=INK, linewidth=0.7, label="track"))
    add_legend(ax, handles, None, (0.0, 1.0), text_size=10)
    finish_picture(ax, 20)
    return fig


def picture_hexagons(paths, base, numbers, size):
    """Method picture 3: damaging swaths on the hexagon grid, colored by the unsmoothed yearly chance."""
    x, y = reproject(CLOSE_UP_AT[0], CLOSE_UP_AT[1], GCS_WKID, ALBERS_WKID)
    fig, ax = start_map(size, window_around(x, y, 430e3, size))
    window = ax.get_xlim()[0], ax.get_ylim()[0], ax.get_xlim()[1], ax.get_ylim()[1]
    outlines, values = base["hexagons"]
    classes = numpy.digitize([row[1] for row in values], HAZARD_BREAKS)
    draw_shapes(ax, outlines, face=[HEAT[c] for c in classes], edge="white", width=1.0, zorder=1)
    swaths = read_shapes(layer_in_window(paths.fc("tornado_swaths"), window, strong_tornadoes(numbers)))[0]
    draw_shapes(ax, swaths, face="#4A0A18", edge="#4A0A18", width=0.5, zorder=3)
    handles = [Patch(facecolor="#4A0A18", edgecolor="none", label=f"EF{numbers['min_ef']:.0f}+ path")]
    handles += swatches([HEAT[-1], HEAT[0]], ["high chance", "low chance"])
    add_legend(ax, handles, None, (0.0, 1.0), text_size=10)
    finish_picture(ax, 100)
    return fig


def picture_encounter(paths, base, numbers, size):
    """Method picture 5: the tornado that crossed the most operating turbines."""
    event = pick_encounter(paths, "N_TURBINES DESC")
    hits, window = encounter_window(paths, event, 2500.0)
    fig, ax = start_map(size, window)
    window = ax.get_xlim()[0], ax.get_ylim()[0], ax.get_xlim()[1], ax.get_ylim()[1]
    ax.add_patch(Rectangle(window[:2], window[2] - window[0], window[3] - window[1], facecolor=LAND, zorder=0))
    draw_encounter(ax, paths, base, event, hits, (16, 30))
    handles = [dot(CARDINAL, "inside the path", 5.5, edge=INK), dot(NAVY, "outside", 4.5, edge="white")]
    add_legend(ax, handles, None, (0.0, 1.0), text_size=10)
    finish_picture(ax, 5)
    return fig


def picture_simulation(paths, base, numbers, size):
    """Method picture 6: one recorded track moved at random around its place, near the most exposed farm."""
    farms = base["farms"]
    farm = farms[numpy.argmax(farms["P_HORIZON"])]
    radius = numbers.get("smooth_km", SMOOTH_KM) * 1000.0
    ends = track_ends(paths.fc("tornado_tracks"), strong_tornadoes(numbers))

    # the longest track that happened near the farm, and 60 of its random relocations
    middle = (ends[:, :2] + ends[:, 2:]) / 2.0
    length = numpy.hypot(ends[:, 2] - ends[:, 0], ends[:, 3] - ends[:, 1])
    length[numpy.hypot(middle[:, 0] - farm["SHAPE@X"], middle[:, 1] - farm["SHAPE@Y"]) > 0.7 * radius] = 0.0
    chosen = int(numpy.argmax(length))

    # the circle of the moves stands in the right part of the picture, so that the legend in the
    # upper left corner covers none of it (inch: map meters in one inch on paper)
    width = 4.8 * radius
    inch = width / size[0]
    center_x = middle[chosen][0] + radius - (size[0] / 2.0 - 0.15) * inch
    fig, ax = start_map(size, window_around(center_x, middle[chosen][1] - 0.075 * inch, width, size))
    draw_states(ax, base, face=LAND, edge="white", width=0.8, zorder=1)
    ax.add_collection(LineCollection(ends.reshape(-1, 2, 2), colors=CARDINAL, linewidths=0.7, alpha=0.6, zorder=2))
    rng = numpy.random.default_rng(SEED)
    shift_r = radius * numpy.sqrt(rng.random(60))
    shift_a = 2.0 * math.pi * rng.random(60)
    shift = numpy.column_stack([shift_r * numpy.cos(shift_a), shift_r * numpy.sin(shift_a)])
    moved = ends[chosen] + numpy.hstack([shift, shift])
    ax.add_collection(LineCollection(moved.reshape(-1, 2, 2), colors=GOLD, linewidths=0.9, zorder=3))
    ax.add_patch(Circle(middle[chosen], radius, facecolor="none", edgecolor=INK, linewidth=0.8,
                        linestyle="dashed", zorder=4))
    ax.add_collection(LineCollection(ends[[chosen]].reshape(-1, 2, 2), colors=INK, linewidths=1.8, zorder=5))
    turbines = base["turbines"]
    own = turbines[turbines["PROJECT"] == farm["PROJECT"]]
    ax.scatter(own["SHAPE@X"], own["SHAPE@Y"], s=1.6, color=NAVY, linewidths=0, zorder=6)
    # every kind of line has its legend entry; the box is opaque, so no line shows through it
    handles = [Line2D([], [], color=INK, linewidth=1.8, label="recorded track"),
               Line2D([], [], color=GOLD, linewidth=1.2, label="moved at random"),
               Line2D([], [], color=INK, linewidth=0.8, linestyle="dashed", label=f"{radius / 1000:.0f} km move limit"),
               Line2D([], [], color=CARDINAL, linewidth=0.9, alpha=0.6,
                      label=f"other EF{numbers['min_ef']:.0f}+ tracks"),
               dot(NAVY, "wind farm", 4.0)]
    legend = add_legend(ax, handles, None, (0.0, 1.0), text_size=10)
    legend.get_frame().set_alpha(1.0)
    finish_picture(ax, radius / 1000.0)
    return fig


def make_maps(paths, dpi, messages):
    """Draw every map and chart as a PNG file in output/maps and return the names of the files."""
    if not arcpy.Exists(paths.fc("wind_farms")):
        raise IOError("Run the analysis tool first: its results are not in the project geodatabase.")
    paths.make_folders()
    arcpy.env.overwriteOutput = True
    numbers = {row["name"]: float(row["value"]) for row in read_table(os.path.join(paths.tables, "key_numbers.csv"))}

    # layers that several maps share are read once
    extent = arcpy.Describe(paths.fc("conus")).extent
    base = {
        "window": (extent.XMin - 40e3, extent.YMin - 40e3, extent.XMax + 40e3, extent.YMax + 40e3),
        "states": read_shapes(paths.fc("states"), ["STUSPS", "NAME"], tolerance=1500.0),
        "regions": read_shapes(paths.fc("regions"), ["REGION"], tolerance=1500.0),
        "hexagons": read_shapes(paths.fc("hex_hazard"), ["P_STRIKE", "P_RAW", "Gi_Bin"]),
        "turbines": arcpy.da.FeatureClassToNumPyArray(paths.fc("turbines"), ["SHAPE@X", "SHAPE@Y", "PROJECT", "P_YEAR"],
                                                      null_value={"P_YEAR": 0}),
        "farms": arcpy.da.FeatureClassToNumPyArray(paths.fc("wind_farms"),
                                                   ["SHAPE@X", "SHAPE@Y", "PROJECT", "FIRST_T_STATE", "MW", "P_HORIZON"]),
    }

    # file name, drawing function, width and height in inches (the sizes fit the 24 x 36 inch poster)
    jobs = [("map_hazard.png", map_hazard, (14.3, 8.4)),
            ("map_wind_farms.png", map_farms, (10.8, 5.6)),
            ("map_states.png", map_states, (6.6, 5.6)),
            ("map_case_study.png", map_case_study, (15.6, 5.0)),
            ("map_regions.png", map_regions, (5.8, 2.04)),
            ("chart_regions.png", chart_regions, (8.2, 4.3)),
            ("chart_growth.png", chart_growth, (7.4, 5.6)),
            ("chart_months.png", chart_months, (4.8, 5.6)),
            ("chart_check.png", chart_check, (6.3, 5.6)),
            ("step_1_data.png", picture_data, (3.35, 2.35)),
            ("step_2_swaths.png", picture_swaths, (3.35, 2.35)),
            ("step_3_hexagons.png", picture_hexagons, (3.35, 2.35)),
            ("step_4_hot_spots.png", map_hot_spots, (3.35, 2.35)),
            ("step_5_encounter.png", picture_encounter, (3.35, 2.35)),
            ("step_6_simulation.png", picture_simulation, (3.35, 2.35))]
    saved = []
    with matplotlib.rc_context({"font.family": "Arial", "font.size": 12}):
        for name, draw, size in jobs:
            arcpy.SetProgressorLabel(f"Drawing {name}...")
            try:
                figure = draw(paths, base, numbers, size)
                figure.savefig(os.path.join(paths.maps, name), dpi=dpi)
                saved.append(name)
            except Exception:
                # one figure that fails should not stop the others
                messages.addWarningMessage(f"Could not draw {name}:\n{traceback.format_exc()}")
    messages.addMessage(f"{len(saved)} of {len(jobs)} maps and charts saved in {paths.maps}")
    return saved


# ---------------------------------------------------------------------------
# Stand-alone use (outside the ArcGIS Pro tool dialog):
#   propy TornadoWindExposure.pyt download     download the input datasets
#   propy TornadoWindExposure.pyt analyze      run the analysis with the default settings
#   propy TornadoWindExposure.pyt maps         draw the maps and charts
#   propy TornadoWindExposure.pyt all          all three, in order

def run_directly():
    """True only when Python was started with this file (ArcGIS Pro also loads a toolbox as __main__)."""
    script = sys.argv[0] if getattr(sys, "argv", None) else ""
    if __name__ != "__main__" or not script:
        return False
    return os.path.normcase(os.path.abspath(script)) == os.path.normcase(os.path.abspath(__file__))


if run_directly():
    steps = [step.lower() for step in sys.argv[1:]] or ["all"]
    home = ProjectPaths(os.path.dirname(os.path.abspath(__file__)))
    log = Messenger()
    if "download" in steps or "all" in steps:
        download_all(home, False, log)
    if "analyze" in steps or "all" in steps:
        analyze_exposure(home, FIRST_YEAR, MIN_EF, HEX_KM2, SMOOTH_KM, HORIZON_YR, N_SIM, log)
    if "maps" in steps or "all" in steps:
        make_maps(home, 300, log)
