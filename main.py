
import requests
import bz2
import gzip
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
    return mapping[name]

def get_match_filename(match: dict) -> str:
    # Construct demo filename from extracted match metadata
    # Filename format: YYYY-MM-DD_HHmm_gamemode_map.dem
    date = match["timestamp"].strftime("%Y-%m-%d")
    time = match["timestamp"].strftime("%H%M")
    return f"{date}_{time}_{match['game_mode'].lower()}_{get_map_filename(match['map'])}.dem"


def decompress_demo(compressed: path, out: path) -> bytes:
    extension = compressed.suffix
    if extension == ".gz":
        # gzip
        decompressor = gzip.GzipFile
    elif extension == ".bz2":
        # bzip2
        decompressor = bz2.BZ2File
        pass
    else:
        print("Unknown compression algorithm")
        return bytes()

    with decompressor(compressed, "rb") as src:
        with open(out, "wb") as dst:
            size = 0
            chunk_size = 1024 * 1024  # 1MB

            # Extract demo data
            while True:
                chunk = src.read(chunk_size)
                if not chunk:
                    # Finished reading file, unlink compressed file
                    # compressed.unlink()
                    break

                dst.write(chunk)
                size += len(chunk)

                # Print extraction process
                mb_extracted = size / (1024 * 1024)
                print(f"\rExtracting: {mb_extracted:.1f} MB", end="", flush=True)
    print()


def download_demo(match: dict, output_directory: path = path("demos")):
    filename = get_match_filename(match)

    # Ensure output directory exists
    outfile = output_directory / filename
    outfile.parent.mkdir(parents=True, exist_ok=True)

    if outfile.exists():
        return outfile

    download_link = match["download_link"]
    print(f"Processing demo {download_link}")

    with requests.get(download_link, stream=True, timeout=30) as response:
        if not response.ok:
            print(f"Failed to download {download_link}: {response.text[:200]} ({response.status_code})")
            return None

        size = int(response.headers.get('Content-Length', 0))

        with open(f"{output_directory}/{download_link.split('/')[-1]}", "wb") as file:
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

    decompress_demo(output_directory / download_link.split("/")[-1], outfile)
    print(f"Saved to {outfile}")
    return outfile


def parse_demo(file: path) -> dict:
    print(file)
    parser = DemoParser(str(file))
    max_tick = parser.parse_event("round_end")["tick"].max()
    wanted_fields = ["kills_total", "deaths_total", "mvps", "headshot_kills_total", "ace_rounds_total",
                     "4k_rounds_total", "3k_rounds_total"]
    df = parser.parse_ticks(wanted_fields, ticks=[max_tick])
    print(df)


if __name__ == "__main__":
    with SteamClient() as client:
        client.authenticate()
        matches = client.get_match_data("competitive")

        for match in matches:
            file = download_demo(match)
            data = parse_demo(file)
