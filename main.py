
from steam.client import SteamClient

if __name__ == "__main__":
    with SteamClient() as client:
        client.authenticate()
        demo_links = client.get_demo_links("competitive")
        print(demo_links)
