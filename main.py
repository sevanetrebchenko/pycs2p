
import requests
import bz2
import gzip
import tempfile
import os
from pathlib import Path as path
from demoparser2 import DemoParser
from steam.client import SteamClient


def get_map_filename(name: str) -> str:
    # Non-exhaustive list of (semi) active CS2 maps (Wingman/Competitive)
    # https://developer.valvesoftware.com/wiki/Counter-Strike_2/Maps
    mapping = {
        "Train": "de_train",
        "Agency": "cs_agency",
        "Italy": "cs_italy",
        "Office": "cs_office",
        "Ancient": "de_ancient",
        "Ancient (Night)": "de_ancient_night",
        "Anubis": "de_anubis",
        "Brewery": "de_brewery",
        "Cache": "de_cache",
        "Cobblestone": "de_cbble",
        "Dogtown": "de_dogtown",
        "Dust II": "de_dust2",
        "Grail": "de_grail",
        "Inferno": "de_inferno",
        "Jura": "de_jura",
        "Mirage": "de_mirage",
        "Nuke": "de_nuke",
        "Overpass": "de_overpass",
        "Vertigo": "de_vertigo",
    }
    if name not in mapping:
        print(f"Unknown/unsupported map: {name}")
        return None
    return mapping[name]


def get_match_filename(match: dict) -> str:
    # Construct demo filename from extracted match metadata
    # Filename format: YYYY-MM-DD_HHmm_gamemode_map.dem
    map_filename = get_map_filename(match["map"])
    if not map_filename:
        return None

    date = match["timestamp"].strftime("%Y-%m-%d")
    time = match["timestamp"].strftime("%H%M")
    return f"{date}_{time}_{match['game_mode'].lower()}_{map_filename}.dem"


def decompress_demo(compressed: path) -> bytes:
    extension = compressed.suffix
    if extension == ".gz":
        # gzip
        decompressor = gzip.GzipFile
    elif extension == ".bz2":
        # bzip2
        decompressor = bz2.BZ2File
        pass
    else:
        print(f"Unknown compression format: {extension}")
        return None

    print("Extracting...", end=" ")
    with decompressor(compressed, "rb") as file:
        data = file.read()
        print("\rExtracting... Done")
        return data


def download_demo(url: str) -> path:
    with requests.get(url, stream=True, timeout=30) as response:
        if not response.ok:
            print(f"Failed to download {url}: {response.text[:200]} ({response.status_code})")
            return None

        size = int(response.headers.get('Content-Length', 0))

        # Download compressed file to temp location
        # Maintain the file extension so decompress_demo knows which decompression algorithm to use
        temp = path(tempfile.gettempdir(), os.urandom(24).hex() + url[url.rfind("."):])
        print(f"Downloading to {temp}")
        with open(temp, "wb") as file:
            downloaded = 0

            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    file.write(chunk)
                    downloaded += len(chunk)

                    if size > 0:
                        percent = (downloaded / size) * 100
                        bar_width = 30
                        complete = int(bar_width * downloaded // size)
                        bar = "█" * complete + "-" * (bar_width - complete)

                        mb_downloaded = downloaded / (1024 * 1024)
                        mb_total = size / (1024 * 1024)

                        print(f"\rDownloading: |{bar}| {percent:.1f}% ({mb_downloaded:.1f}/{mb_total:.1f} MB)", end=" ", flush=True)
            print()

        # Return the temp file location where the compressed demo is stored
        return temp


def parse_demo(file: path) -> dict:
    parser = DemoParser(str(file))
    max_tick = parser.parse_event("round_end")["tick"].max()
    wanted_fields = ["kills_total", "deaths_total", "mvps", "headshot_kills_total", "ace_rounds_total",
                     "4k_rounds_total", "3k_rounds_total"]
    df = parser.parse_ticks(wanted_fields, ticks=[max_tick])
    print(df)


def process_match(match: dict):
    url = match["download_link"]
    match_filename = get_match_filename(match)
    if not match_filename:
        print(f"Skipping demo {url}")
        return

    output_filename = path("demos") / match_filename

    print(f"Processing demo {url}")

    # Skip downloading demos that have already been downloaded
    if not output_filename.exists():
        compressed = download_demo(url)
        contents = decompress_demo(compressed)

        # Write binary contents to file
        if contents:
            with open(output_filename, "wb") as file:
                file.write(contents)
            print(f"Saved to {output_filename}")

            compressed.unlink()

    parsed = parse_demo(output_filename)


if __name__ == "__main__":
    with SteamClient() as client:
        if not client.authenticate():
            exit()

        for match in client.get_match_data("competitive"):
            process_match(match)
