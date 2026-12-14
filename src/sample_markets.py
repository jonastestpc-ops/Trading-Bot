"""Built-in historical market examples and their local CSV filenames."""

from __future__ import annotations

SAMPLE_MARKETS: dict[str, tuple[str, str]] = {
    "BTC-USD": ("Bitcoin (BTC)", "BTC-USD.csv"),
    "ETH-USD": ("Ethereum (ETH)", "ETH-USD.csv"),
    "ADA-USD": ("Cardano (ADA)", "ADA-USD.csv"),
    "SOL-USD": ("Solana (SOL)", "SOL-USD.csv"),
    "XRP-USD": ("XRP (XRP)", "XRP-USD.csv"),
    "DOGE-USD": ("Dogecoin (DOGE)", "DOGE-USD.csv"),
    "BNB-USD": ("BNB (BNB)", "BNB-USD.csv"),
    "AVAX-USD": ("Avalanche (AVAX)", "AVAX-USD.csv"),
    "DOT-USD": ("Polkadot (DOT)", "DOT-USD.csv"),
    "LINK-USD": ("Chainlink (LINK)", "LINK-USD.csv"),
    "NVDA": ("NVIDIA (NVDA)", "NVDA.csv"),
}
