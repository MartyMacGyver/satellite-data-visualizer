# Satellite Data Visualizer for Python

A Python 3.11+ tool for visualizing satellite positions from GP (general perturbations) orbital data, in CSV or TLE (two-line element set) format, using matplotlib and your choice of graphical backends (Tcl/Tk by default).

![Sample screenshot](/docs/screenshot.png?raw=true)

More about [GP data formats](https://celestrak.org/NORAD/documentation/gp-data-formats.php) and [TLE data](https://en.wikipedia.org/wiki/Two-line_element_set)

Note: This is tested using Python 3.15 on Windows and should work with Python 3.11 or later. Earlier versions were also tested on OS X, and as long as the same libraries are available in your OS this should work there as well.

## Installation

Install Python 3.11 or later

Optional: [use `venv` to create a workspace](https://docs.python.org/3/library/venv.html) (it's a nice, clean way to manage application-specific dependencies)

Install requirements: `pip install -U -r requirements.txt`

Select a backend: This application initially uses the Tcl/Tk ('TkAgg') backend that's available on most systems by default, but I've successfully used the Qt5 ('Qt5Agg') and wxPython ('WxAgg') backends instead. You can change this in `config.ini`. Additional requirements as follows:

* Qt5Agg: `pip install -U pyqt5`
* WxAgg: `pip install -U wxpython`

OS X note: If you see `"urllib.error.URLError: <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"`, this is [a known issue](https://stackoverflow.com/a/42098127/760905). To fix it:

* Open the Finder
* Go to `Applications` -> `Python 3.15` (or the version you installed)
* Run `Install Certificates.command`

## Usage

Place names are looked up using [Open-Meteo's geocoding API](https://open-meteo.com/en/docs/geocoding-api), which is free for non-commercial use and doesn't need an API key. Each place is looked up once and remembered in `tledata/places.json`. If you enter coordinates (and optional elevation) instead, nothing is looked up.

Run: `satellite-data-visualizer.py`

Enter a location (in quotes on the command line, or at the prompt):

* H:M:S coordinates (specify N/S and E/W, or use -/+ degrees relative to N,E)
* Decimal coordinates (-/+ degrees relative to N,E)
  * Elevation is optional with coordinate entries (default is 0.0m)
* or the name of a city or town, e.g., "Seattle" or "Paris, TX, USA" (not a street address or landmark)
  * Elevation is automatically looked up for place name entries

Choosing data sources:

* Use the checkboxes at the bottom right to show or hide each data source. Their colors match the dots on the plot.
* Sources with `show = no` in `config.ini` start out hidden. This includes space stations, recent launches, satellites about to re-enter, debris and unidentified objects.
* A satellite in several sources stays visible while any of them is shown, using the color of the last one shown
* Tracked satellites and search results include hidden data sources

Tracking satellites:

* Tracked satellites are shown as stars, with labels you can turn off using "Show labels"
* Click a satellite to add it to the tracking list, or click it again to remove it
* Or click the "Find satellite" box, type a name (or part of one), catalog number or international designator, and press Enter
  * Satellites below the horizon can be tracked too, and have a negative altitude
  * Suggestions appear as you type: click one, or use the up/down arrows and Enter. Tab completes the name.
  * Without a suggestion selected, Enter adds every match, up to 20
* Click a row in the tracking list to open that satellite's page in your browser. Choose the site at the bottom right: [N2YO](https://www.n2yo.com), [Heavens-Above](https://www.heavens-above.com) or [Satcat.com](https://www.satcat.com)
  * Some classified satellites and unidentified objects have placeholder or temporary numbers (70000 to 99999, or 270000 and up), so they have no page
* Right-click an empty area to clear the list
* The "Look" column shows where to look: degrees above the horizon and compass direction, e.g., "78.2° NNW"
* The "Age" column shows how old the orbit data is, in days or years. Positions get less accurate with age, and can't be computed at all ("n/a") if the data is too old.

Interesting locations (elevations for coordinate pairs are up to the user):

* 90:00:00.0N,   0:00:00.0W = Geographic North Pole
* 90:00:00.0S,   0:00:00.0E = Geographic South Pole
* 86:17:24.0N, 160:03:36.0W = North Magnetic Pole (2015)
* 64:31:48.0S, 137:51:36.0E = South Magnetic Pole (2015)
* 80:30:00.0N,  72:48:00.0W = North Geomagnetic Pole (2017)
* 80:30:00.0S, 107:12:00.0E = South Geomagnetic Pole (2017)
* 00:00:00.0N, xxx:xx:xx.xE = Longitudes along the equator
* "Pontianak, Indonesia" and "Quito, Ecuador" are places right on the equator

## Data sources

Sources are listed in `config.ini`. Each has a `format`:

* `csv` for GP data in CSV format, such as [CelesTrak's current data](https://celestrak.org/NORAD/elements/)
* `tle` for two-line element sets, optionally zipped (the default). This format can't represent the 6-digit catalog numbers given to newer objects.

Downloads are cached in `tledata` and aren't requested again for 2 hours. CelesTrak refuses repeat downloads of data that hasn't changed and may block clients that keep trying, so avoid deleting the cache.

## Development

The app saves the last location you enter to `config.ini`. To keep it out of your commits, enable the included Git hook once per clone:

`git config core.hooksPath .githooks`

The hook commits the existing `default_location` and leaves your own copy alone. To change the default on purpose, use `git commit --no-verify`.

## Credits

This project is a fork of the code provided on Reddit by /u/chknoodle_aggie in the [thread](https://www.reddit.com/r/Python/comments/3gwzjr/using_pyephem_i_just_plotted_every_tleinfo/).

This project also includes elements of the Python 3 port of this code by pklaus as published at <https://gist.github.com/pklaus/469e603b105905170992>

Orbital data is sourced from [CelesTrak](https://celestrak.org/) and [Mike McCants](https://www.mmccants.org/tles/index.html).

Place names are looked up using [Open-Meteo](https://open-meteo.com/) (CC BY 4.0), based on data from [GeoNames](https://www.geonames.org/).

## TODO

Things for the future:

* Set each data source's color with a color picker
* Possibly keep tracked satellite labels from overlapping, if it stays simple in congested spots
