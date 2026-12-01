"""Make a separate, EMPTY wallet whose Polymarket API keys let a server read live Chainlink prices (PolyBolt).

Why: PolyBolt needs CLOB API credentials. Putting your real wallet key on a server is risky; these keys belong
to a brand-new wallet with no money, and API keys alone cannot sign orders. NEVER send funds to this wallet.

Run it yourself, from the project folder:
    python3 scripts/make_data_wallet.py

It writes polybolt_data_wallet.env (private, ignored by git) and prints the 3 lines to paste into Render:
    POLYBOLT_API_KEY, POLYBOLT_API_SECRET, POLYBOLT_API_PASSPHRASE
It also checks the keys work by reading one live Chainlink BTC price from PolyBolt.
"""
import asyncio
import json
import os
import ssl
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # project root

OUT = "polybolt_data_wallet.env"


def main():
    if os.path.exists(OUT):
        sys.exit(f"{OUT} already exists; delete it first if you really want a new data wallet.")
    from eth_account import Account
    try:
        from py_clob_client.client import ClobClient
    except ImportError:
        from py_clob_client_v2 import ClobClient

    acct = Account.create()
    key = acct.key.hex()
    key = key if key.startswith("0x") else "0x" + key
    client = ClobClient(host="https://clob.polymarket.com", chain_id=137, key=key, signature_type=0)
    from polymarket_sentinel.crypto_5m.chainlink_feed import clob_api_creds
    creds = clob_api_creds(client)
    if not (creds and creds.api_key and creds.api_secret and creds.api_passphrase):
        sys.exit("Polymarket did not return API keys for the new wallet; nothing was saved.")

    price = asyncio.run(check_polybolt(creds))

    fd = os.open(OUT, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Data-only wallet for PolyBolt prices. EMPTY: never send money to it.\n")
        f.write(f"# Address: {acct.address}\n")
        f.write(f"# Private key (only needed to make new API keys later): {key}\n")
        f.write(f"POLYBOLT_API_KEY={creds.api_key}\n")
        f.write(f"POLYBOLT_API_SECRET={creds.api_secret}\n")
        f.write(f"POLYBOLT_API_PASSPHRASE={creds.api_passphrase}\n")

    print(f"\nData wallet: {acct.address}  (empty; never fund it)")
    print(f"PolyBolt check: {'OK, live Chainlink BTC = $' + format(price, ',.2f') if price else 'no price yet (keys saved anyway)'}")
    print(f"Saved to {OUT} (private file, ignored by git).\n")
    print("Paste these 3 into Render -> your service -> Environment -> Add Environment Variable, then Save:\n")
    print(f"POLYBOLT_API_KEY={creds.api_key}")
    print(f"POLYBOLT_API_SECRET={creds.api_secret}")
    print(f"POLYBOLT_API_PASSPHRASE={creds.api_passphrase}")


async def check_polybolt(creds, seconds=15.0):
    """Log in to PolyBolt with the new keys and wait for one Chainlink BTC price; None if none arrives."""
    import websockets
    try:
        async with websockets.connect("wss://ws-live-v2.polymarket.com/ws", ssl=ssl.create_default_context(),
                                      open_timeout=10) as ws:
            await ws.send(json.dumps({"op": "auth", "rid": "a", "auth": {
                "apiKey": creds.api_key, "secret": creds.api_secret, "passphrase": creds.api_passphrase}}))
            loop = asyncio.get_running_loop()
            end = loop.time() + seconds
            while loop.time() < end:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=end - loop.time()))
                if m.get("op") == "authed":
                    await ws.send(json.dumps({"op": "subscribe", "rid": "s", "subscriptions": [
                        {"channel": "price.crypto", "filter": {"symbol": "btcusd", "provider": "chainlink"}}]}))
                elif m.get("op") == "error":
                    print(f"PolyBolt said: {m.get('code')}")
                    return None
                p = m.get("payload") or {}
                v = p.get("value") if p.get("value") is not None else ((p.get("data") or [{}])[-1].get("value"))
                if v:
                    return float(v)
    except Exception as e:
        print(f"PolyBolt check failed: {type(e).__name__}")
    return None


if __name__ == "__main__":
    main()
