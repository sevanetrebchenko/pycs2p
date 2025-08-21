
import requests
import os
from steam.client import SteamClient

output_directory = "demos"

if __name__ == "__main__":
    with SteamClient() as client:
        client.authenticate()
        demo_links = client.get_demo_links("competitive")

        # Ensure output directory exists
        if not os.path.exists(output_directory):
            os.mkdir(output_directory)

        for url in demo_links:
            print(f"Downloading {url}...", end=" ")
            response = requests.get(url)
            filename = url.split("/")[-1]

            with open(f"{output_directory}/{filename}", "wb") as file:
                file.write(response.content)

            print("Done")
