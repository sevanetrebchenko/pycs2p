import argparse
import bz2
import gzip
import os
import shutil
import sys
import tempfile
from pathlib import Path as path

import requests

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
        raise RuntimeError(f"Unknown/unsupported map: {name}")

    return mapping[name]


def get_match_filename(match: dict) -> str:
    # Construct demo filename from extracted match metadata
    # Filename format: YYYY-MM-DD_HHmm_gamemode_map.dem
    map_filename = get_map_filename(match["map"])
    date = match["timestamp"].strftime("%Y-%m-%d")
    time = match["timestamp"].strftime("%H%M")
    return f"{date}_{time}_{match['game_mode'].lower()}_{map_filename}.dem"


def decompress_demo(compressed: path, output_filename: path) -> None:
    extension = compressed.suffix
    if extension == ".gz":
        # gzip
        decompressor = gzip.GzipFile
    elif extension == ".bz2":
        # bzip2
        decompressor = bz2.BZ2File
    else:
        raise RuntimeError(f"Unknown compression format: {extension}")

    # Demos are written under a temporary name and renamed once complete
    partial_filename = output_filename.with_name(output_filename.name + ".partial")
    print("Extracting...")
    with decompressor(compressed, "rb") as src, open(partial_filename, "wb") as dst:
        shutil.copyfileobj(src, dst)

    os.replace(partial_filename, output_filename)


def download_demo(url: str) -> path:
    with requests.get(url, stream=True, timeout=30) as response:
        if not response.ok:
            raise RuntimeError(f"Failed to download {url}: {response.text[:200]} ({response.status_code})")

        size = int(response.headers.get('Content-Length', 0))

        # The progress bar is only drawn in a terminal
        running_in_terminal = sys.stdout.isatty() and size > 0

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

                    if running_in_terminal:
                        percent = (downloaded / size) * 100
                        bar_width = 30
                        complete = int(bar_width * downloaded // size)
                        bar = "█" * complete + "-" * (bar_width - complete)

                        mb_downloaded = downloaded / (1024 * 1024)
                        mb_total = size / (1024 * 1024)

                        print(f"\rDownloading: |{bar}| {percent:.1f}% ({mb_downloaded:.1f}/{mb_total:.1f} MB)", end=" ", flush=True)

            if running_in_terminal:
                print()

        # Return the temp file location where the compressed demo is stored
        return temp


def process_match(match: dict, output_directory: path) -> None:
    url = match["download_link"]
    output_filename = output_directory / get_match_filename(match)

    # Skip downloading demos that have already been downloaded
    if output_filename.exists():
        return

    print(f"Processing demo {url}")

    compressed = download_demo(url)
    try:
        decompress_demo(compressed, output_filename)
    finally:
        compressed.unlink()

    print(f"Saved to {output_filename}")


def download_demos(game: str, username: str, output_directory: path, credentials_directory: path) -> None:
    if game != "cs2":
        raise RuntimeError(f"No download method for {game}")

    client = SteamClient(credentials_directory)
    client.load_session(username)

    matches = client.get_match_data("competitive")

    # Download all matches, failures are reported once all matches have been processed
    failures = []
    for match in matches:
        try:
            process_match(match, output_directory)
        except Exception as error:
            print(f"Failed to process demo {match['download_link']}: {error}", file=sys.stderr)
            failures.append(match)

    if failures:
        raise RuntimeError(f"Failed to process {len(failures)} of {len(matches)} demos")


def main() -> int:
    parser = argparse.ArgumentParser()

    parsers = parser.add_subparsers(dest="command", required=True)
    parsers.add_parser("login")

    download_parser = parsers.add_parser("download-demo")
    download_parser.add_argument("--game", required=True, choices=["cs2", "deadlock"])
    download_parser.add_argument("--username", required=True)
    download_parser.add_argument("--output-directory", required=True, type=path)

    args = parser.parse_args()

    try:
        credentials_directory = os.environ.get("STEAM_CREDENTIALS_DIRECTORY")
        if not credentials_directory:
            raise RuntimeError("STEAM_CREDENTIALS_DIRECTORY is not set")

        if args.command == "login":
            SteamClient(path(credentials_directory)).login()
        else:
            download_demos(args.game, args.username, args.output_directory, path(credentials_directory))

    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
