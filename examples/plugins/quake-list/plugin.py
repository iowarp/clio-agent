"""A tab that reads a public service on the internet. The page asks it, with no function."""

from clio import Plugin, Tab


class QuakeList(Plugin):
    """Lists the earthquakes of the last day, from the USGS."""

    tabs = [Tab("quakes", title="Earthquakes", icon="map", page="views/quakes.html")]
    network = ["earthquake.usgs.gov"]
