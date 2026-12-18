from concurrent.futures import ThreadPoolExecutor
import json
import time
import urllib.request

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

_market_cache = {"timestamp": 0, "data": None}
_widgets_cache = {"timestamp": 0, "data": None}

# 25 Top BIST 100 (Borsa İstanbul) Companies
BIST_STOCKS_META = [
    ("THYAO.IS", "THYAO", "Türk Hava Yolları", 322.0, -1.2),
    ("ASELS.IS", "ASELS", "Aselsan Elektronik", 316.0, 1.8),
    ("GARAN.IS", "GARAN", "Garanti BBVA", 144.3, 0.7),
    ("KCHOL.IS", "KCHOL", "Koç Holding", 196.5, 0.9),
    ("TUPRS.IS", "TUPRS", "Tüpraş Rafineri", 152.4, -0.4),
    ("BIMAS.IS", "BIMAS", "BİM Mağazalar", 518.0, 1.5),
    ("AKBNK.IS", "AKBNK", "Akbank T.A.Ş.", 64.8, 0.6),
    ("FROTO.IS", "FROTO", "Ford Otosan", 985.0, 1.1),
    ("EREGL.IS", "EREGL", "Erdemir Demir Çelik", 52.4, -0.3),
    ("SISE.IS", "SISE", "Şişecam Topluluğu", 44.2, 0.5),
    ("SAHOL.IS", "SAHOL", "Sabancı Holding", 98.4, 1.2),
    ("YKBNK.IS", "YKBNK", "Yapı Kredi Bankası", 31.8, 0.8),
    ("ISCTR.IS", "ISCTR", "Türkiye İş Bankası", 14.9, 0.4),
    ("TCELL.IS", "TCELL", "Turkcell İletişim", 96.2, 1.6),
    ("TTKOM.IS", "TTKOM", "Türk Telekom", 48.5, 0.9),
    ("ENKAI.IS", "ENKAI", "Enka İnşaat", 54.0, 1.1),
    ("TOASO.IS", "TOASO", "Tofaş Türk Otomobil", 218.0, -0.7),
    ("ARCLK.IS", "ARCLK", "Arçelik A.Ş.", 142.0, 0.3),
    ("PGSUS.IS", "PGSUS", "Pegasus Hava Taşımacılığı", 234.5, 1.9),
    ("MGROS.IS", "MGROS", "Migros Ticaret", 512.0, 1.4),
    ("ASTOR.IS", "ASTOR", "Astor Enerji", 112.5, 2.3),
    ("SASA.IS", "SASA", "Sasa Polyester", 4.15, -0.5),
    ("PETKM.IS", "PETKM", "Petkim Petrokimya", 19.8, 0.2),
    ("KONTR.IS", "KONTR", "Kontrolmatik Teknoloji", 48.9, 1.7),
    ("HEKTS.IS", "HEKTS", "Hektaş Ticaret", 4.02, -0.2),
]

# 22 Top Global Most Valuable Companies
GLOBAL_STOCKS_META = [
    ("NVDA", "NVDA", "NVIDIA Corp.", "$3.4T", 125.5, 1.4),
    ("AAPL", "AAPL", "Apple Inc.", "$3.5T", 342.5, 0.8),
    ("MSFT", "MSFT", "Microsoft Corp.", "$3.1T", 484.5, -0.6),
    ("AMZN", "AMZN", "Amazon.com Inc.", "$2.2T", 214.2, 1.1),
    ("GOOGL", "GOOGL", "Alphabet (Google)", "$2.1T", 182.4, 0.9),
    ("META", "META", "Meta Platforms", "$1.5T", 595.0, 1.3),
    ("TSLA", "TSLA", "Tesla Inc.", "$1.1T", 345.8, -1.5),
    ("BRK-B", "BRK.B", "Berkshire Hathaway", "$1.0T", 468.0, 0.4),
    ("TSM", "TSM", "TSMC Semiconductor", "$980B", 192.0, 1.8),
    ("AVGO", "AVGO", "Broadcom Inc.", "$830B", 178.5, 1.2),
    ("LLY", "LLY", "Eli Lilly & Co.", "$790B", 825.0, 0.7),
    ("WMT", "WMT", "Walmart Inc.", "$710B", 88.4, 0.9),
    ("JPM", "JPM", "JPMorgan Chase", "$690B", 242.0, 0.5),
    ("V", "V", "Visa Inc.", "$610B", 310.5, 0.6),
    ("XOM", "XOM", "Exxon Mobil", "$520B", 118.2, -0.4),
    ("MA", "MA", "Mastercard Inc.", "$490B", 525.0, 0.8),
    ("ORCL", "ORCL", "Oracle Corp.", "$480B", 186.0, 1.5),
    ("NFLX", "NFLX", "Netflix Inc.", "$390B", 885.0, 2.1),
    ("COST", "COST", "Costco Wholesale", "$420B", 945.0, 0.7),
    ("AMD", "AMD", "Advanced Micro Devices", "$230B", 142.0, 1.6),
    ("DIS", "DIS", "Walt Disney Co.", "$210B", 115.4, 0.5),
    ("INTC", "INTC", "Intel Corp.", "$105B", 24.8, -0.9),
]

# 30 Major Turkish Cities Across All 7 Regions
TURKISH_CITIES_META = [
    ("İstanbul", 41.0082, 28.9784),
    ("Ankara", 39.9208, 32.8541),
    ("İzmir", 38.4192, 27.1287),
    ("Antalya", 36.8841, 30.7056),
    ("Bursa", 40.1885, 29.0610),
    ("Adana", 37.0000, 35.3213),
    ("Konya", 37.8746, 32.4932),
    ("Gaziantep", 37.0662, 37.3833),
    ("Trabzon", 41.0027, 39.7168),
    ("Kocaeli", 40.8533, 29.8815),
    ("Mersin", 36.8121, 34.6415),
    ("Diyarbakır", 37.9144, 40.2306),
    ("Kayseri", 38.7312, 35.4787),
    ("Eskişehir", 39.7767, 30.5206),
    ("Samsun", 41.2867, 36.3300),
    ("Şanlıurfa", 37.1591, 38.7969),
    ("Denizli", 37.7765, 29.0864),
    ("Sakarya", 40.7569, 30.3783),
    ("Muğla", 37.2153, 28.3636),
    ("Hatay", 36.2021, 36.1606),
    ("Manisa", 38.6191, 27.4289),
    ("Malatya", 38.3552, 38.3095),
    ("Erzurum", 39.9043, 41.2679),
    ("Van", 38.4891, 43.4089),
    ("Kahramanmaraş", 37.5858, 36.9371),
    ("Balıkesir", 39.6484, 27.8826),
    ("Aydın", 37.8560, 27.8416),
    ("Tekirdağ", 40.9833, 27.5167),
    ("Sivas", 39.7477, 37.0179),
    ("Rize", 41.0201, 40.5234),
]

TURKISH_TEAM_NAME_FIX = {
    "Galatasaray": "Galatasaray",
    "Trabzonspor": "Trabzonspor",
    "Besiktas": "Beşiktaş",
    "Amed SFK": "Amed SK",
    "Kasimpasa": "Kasımpaşa",
    "Fenerbahce": "Fenerbahçe",
    "Kocaelispor": "Kocaelispor",
    "Goztepe": "Göztepe",
    "Istanbul BB": "İstanbul Başakşehir",
    "Istanbul Basaksehir": "İstanbul Başakşehir",
    "Caykur Rizespor": "Çaykur Rizespor",
    "Çorum FK": "Çorum FK",
    "Corum FK": "Çorum FK",
    "Genclerbirli": "Gençlerbirliği",
    "Genclerbirligi": "Gençlerbirliği",
    "Erzurumspor FK": "Erzurumspor FK",
    "Erzurum BB": "Erzurumspor FK",
    "Alanyaspor": "Corendon Alanyaspor",
    "Konyaspor": "Tümosan Konyaspor",
    "Gaziantep FK": "Gaziantep FK",
    "Gazişehir Gaziantep": "Gaziantep FK",
    "Samsunspor": "Samsunspor",
    "Eyüpspor": "Eyüpspor",
    "Eyupspor": "Eyüpspor",
}


def _weather_code_to_turkish(code: int) -> tuple[str, str, str]:
    if code == 0:
        return ("Açık & Güneşli", "fa-sun", "text-amber-500")
    if code in (1, 2):
        return ("Parçalı Bulutlu", "fa-cloud-sun", "text-amber-400")
    if code == 3:
        return ("Çok Bulutlu", "fa-cloud", "text-slate-400")
    if code in (45, 48):
        return ("Sisli", "fa-smog", "text-slate-400")
    if code in (51, 53, 55, 61, 63, 65, 80, 81, 82):
        return ("Yağmurlu", "fa-cloud-showers-heavy", "text-sky-500")
    if code in (71, 73, 75, 77, 85, 86):
        return ("Kar Yağışlı", "fa-snowflake", "text-cyan-400")
    if code in (95, 96, 99):
        return ("Gökgürültülü Fırtına", "fa-cloud-bolt", "text-indigo-500")
    return ("Az Bulutlu", "fa-cloud-sun", "text-amber-400")


def _fetch_super_lig_standings() -> list[dict]:
    fallback = [
        {"rank": 1, "team": "Galatasaray", "logo": "", "played": 12, "win": 10, "draw": 1, "loss": 1, "gd": "+13", "points": 31},
        {"rank": 2, "team": "Trabzonspor", "logo": "", "played": 12, "win": 9, "draw": 1, "loss": 2, "gd": "+19", "points": 28},
        {"rank": 3, "team": "Beşiktaş", "logo": "", "played": 12, "win": 8, "draw": 1, "loss": 3, "gd": "+13", "points": 25},
        {"rank": 4, "team": "Amed SK", "logo": "", "played": 12, "win": 7, "draw": 2, "loss": 3, "gd": "+11", "points": 23},
        {"rank": 5, "team": "Kasımpaşa", "logo": "", "played": 12, "win": 6, "draw": 5, "loss": 1, "gd": "+7", "points": 23},
        {"rank": 6, "team": "Fenerbahçe", "logo": "", "played": 12, "win": 6, "draw": 2, "loss": 4, "gd": "+19", "points": 20},
        {"rank": 7, "team": "Kocaelispor", "logo": "", "played": 12, "win": 6, "draw": 2, "loss": 4, "gd": "+4", "points": 20},
        {"rank": 8, "team": "Göztepe", "logo": "", "played": 12, "win": 5, "draw": 3, "loss": 4, "gd": "+4", "points": 18},
        {"rank": 9, "team": "İstanbul Başakşehir", "logo": "", "played": 11, "win": 5, "draw": 2, "loss": 4, "gd": "+2", "points": 17},
        {"rank": 10, "team": "Çaykur Rizespor", "logo": "", "played": 12, "win": 5, "draw": 2, "loss": 5, "gd": "-1", "points": 17},
        {"rank": 11, "team": "Çorum FK", "logo": "", "played": 11, "win": 5, "draw": 1, "loss": 5, "gd": "0", "points": 16},
        {"rank": 12, "team": "Gençlerbirliği", "logo": "", "played": 12, "win": 4, "draw": 2, "loss": 6, "gd": "-8", "points": 14},
        {"rank": 13, "team": "Erzurumspor FK", "logo": "", "played": 12, "win": 4, "draw": 2, "loss": 6, "gd": "-8", "points": 14},
        {"rank": 14, "team": "Corendon Alanyaspor", "logo": "", "played": 12, "win": 3, "draw": 3, "loss": 6, "gd": "-10", "points": 12},
        {"rank": 15, "team": "Tümosan Konyaspor", "logo": "", "played": 12, "win": 2, "draw": 2, "loss": 8, "gd": "-10", "points": 8},
        {"rank": 16, "team": "Gaziantep FK", "logo": "", "played": 12, "win": 2, "draw": 2, "loss": 8, "gd": "-11", "points": 8},
        {"rank": 17, "team": "Samsunspor", "logo": "", "played": 12, "win": 2, "draw": 1, "loss": 9, "gd": "-16", "points": 7},
        {"rank": 18, "team": "Eyüpspor", "logo": "", "played": 12, "win": 1, "draw": 0, "loss": 11, "gd": "-28", "points": 3},
    ]
    try:
        url = "https://site.api.espn.com/apis/v2/sports/soccer/tur.1/standings"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        data = json.loads(urllib.request.urlopen(req, timeout=4).read().decode("utf-8"))
        entries = data["children"][0]["standings"]["entries"]
        rows = []
        # All 18 teams in the Trendyol Süper Lig!
        for idx, e in enumerate(entries[:18], start=1):
            stats = {s["name"]: s["displayValue"] for s in e.get("stats", [])}
            team_info = e.get("team", {})
            logos = team_info.get("logos", [])
            logo_url = logos[0]["href"] if logos else ""
            raw_name = team_info.get("shortDisplayName") or team_info.get("displayName", "")
            clean_name = TURKISH_TEAM_NAME_FIX.get(raw_name, raw_name)
            rows.append(
                {
                    "rank": int(stats.get("rank", idx)),
                    "team": clean_name,
                    "logo": logo_url,
                    "played": stats.get("gamesPlayed", "12"),
                    "win": stats.get("wins", "0"),
                    "draw": stats.get("ties", "0"),
                    "loss": stats.get("losses", "0"),
                    "gd": stats.get("pointDifferential", "0"),
                    "points": stats.get("points", "0"),
                }
            )
        return rows if rows else fallback
    except Exception:
        return fallback


def _fetch_stocks_and_commodities() -> dict:
    # Yahoo Finance spark endpoint allows up to ~20 symbols per call; split into 2 fast requests
    bist_symbols = [s[0] for s in BIST_STOCKS_META]
    global_symbols = [s[0] for s in GLOBAL_STOCKS_META]
    extra_symbols = ["GC=F", "SI=F", "BTC-USD", "ETH-USD", "BZ=F"]

    spark_data = {}
    batches = [
        bist_symbols[:15],
        bist_symbols[15:] + extra_symbols,
        global_symbols[:12],
        global_symbols[12:],
    ]
    for batch in batches:
        if not batch:
            continue
        try:
            syms_str = ",".join(batch)
            url = f"https://query1.finance.yahoo.com/v8/finance/spark?symbols={syms_str}&range=1d&interval=1d"
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            part = json.loads(urllib.request.urlopen(req, timeout=4).read().decode("utf-8"))
            spark_data.update(part)
        except Exception:
            continue

    def _extract_price_pct(sym: str, default_price: float, default_pct: float) -> tuple[float, float]:
        info = spark_data.get(sym, {})
        closes = [c for c in (info.get("close") or []) if c is not None]
        if closes:
            price = float(closes[-1])
            prev = float(info.get("chartPreviousClose") or price)
            pct = ((price - prev) / prev * 100.0) if prev else 0.0
            return price, pct
        return default_price, default_pct

    bist_rows = []
    for sym, code, name, d_p, d_pct in BIST_STOCKS_META:
        price, pct = _extract_price_pct(sym, d_p, d_pct)
        bist_rows.append(
            {
                "code": code,
                "name": name,
                "price": f"{price:,.2f} ₺",
                "change": f"{pct:+.2f}%",
                "up": pct >= 0,
            }
        )

    global_rows = []
    for sym, code, name, mcap, d_p, d_pct in GLOBAL_STOCKS_META:
        price, pct = _extract_price_pct(sym, d_p, d_pct)
        global_rows.append(
            {
                "code": code,
                "name": name,
                "mcap": mcap,
                "price": f"${price:,.2f}",
                "change": f"{pct:+.2f}%",
                "up": pct >= 0,
            }
        )

    gold_oz, gold_pct = _extract_price_pct("GC=F", 2650.0, 0.85)
    silver_oz, silver_pct = _extract_price_pct("SI=F", 31.20, 0.65)
    btc_usd, btc_pct = _extract_price_pct("BTC-USD", 92450.0, 2.15)
    eth_usd, eth_pct = _extract_price_pct("ETH-USD", 3340.0, 1.75)
    brent_usd, brent_pct = _extract_price_pct("BZ=F", 74.80, -0.45)

    return {
        "bist_stocks": bist_rows,
        "global_stocks": global_rows,
        "commodities": {
            "gold_oz": (gold_oz, gold_pct),
            "silver_oz": (silver_oz, silver_pct),
            "btc_usd": (btc_usd, btc_pct),
            "eth_usd": (eth_usd, eth_pct),
            "brent_usd": (brent_usd, brent_pct),
        },
    }


def _fetch_fx_rates() -> dict:
    defaults = {
        "usd_try": 50.58,
        "eur_try": 55.52,
        "gbp_try": 64.25,
        "chf_try": 57.10,
        "cad_try": 36.40,
        "aud_try": 33.15,
        "jpy100_try": 33.80,
        "sar_try": 13.48,
        "azn_try": 29.75,
        "rub_try": 0.52,
    }
    try:
        req = urllib.request.Request(
            "https://open.er-api.com/v6/latest/USD",
            headers={"User-Agent": USER_AGENT},
        )
        data = json.loads(urllib.request.urlopen(req, timeout=4).read().decode("utf-8"))
        rates = data.get("rates", {})
        if "TRY" in rates:
            usd_try = float(rates["TRY"])
            defaults["usd_try"] = usd_try
            for code, key, mult in [
                ("EUR", "eur_try", 1.0),
                ("GBP", "gbp_try", 1.0),
                ("CHF", "chf_try", 1.0),
                ("CAD", "cad_try", 1.0),
                ("AUD", "aud_try", 1.0),
                ("JPY", "jpy100_try", 100.0),
                ("SAR", "sar_try", 1.0),
                ("AZN", "azn_try", 1.0),
                ("RUB", "rub_try", 1.0),
            ]:
                if code in rates and rates[code]:
                    defaults[key] = (usd_try / float(rates[code])) * mult
    except Exception:
        pass

    return defaults


def _fetch_turkish_cities_weather() -> list[dict]:
    fallback = [
        {"city": c[0], "temp": "18°C", "condition": "Parçalı Bulutlu", "icon": "fa-cloud-sun", "color": "text-amber-400", "wind": "12 km/s"}
        for c in TURKISH_CITIES_META
    ]
    try:
        lats = ",".join(str(c[1]) for c in TURKISH_CITIES_META)
        lons = ",".join(str(c[2]) for c in TURKISH_CITIES_META)
        url = f"https://api.open-meteo.com/v1/forecast?latitude={lats}&longitude={lons}&current_weather=true"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        raw_list = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))
        rows = []
        for idx, (city_name, _, _) in enumerate(TURKISH_CITIES_META):
            cw = raw_list[idx].get("current_weather", {}) if idx < len(raw_list) else {}
            temp_val = round(float(cw.get("temperature", 18)))
            wind_val = round(float(cw.get("windspeed", 10)))
            code = int(cw.get("weathercode", 1))
            cond_txt, icon_cls, color_cls = _weather_code_to_turkish(code)
            rows.append(
                {
                    "city": city_name,
                    "temp": f"{temp_val}°C",
                    "condition": cond_txt,
                    "icon": icon_cls,
                    "color": color_cls,
                    "wind": f"{wind_val} km/s",
                }
            )
        return rows if rows else fallback
    except Exception:
        return fallback


def get_sidebar_live_widgets() -> dict:
    """
    Fetches all 5 expanded live sidebar tables in parallel with 10-minute memory caching:
    1) Trendyol Süper Lig Puan Durumu (All 18 Teams)
    2) BIST 100 Değerli Hisseler (25 Borsa İstanbul Companies)
    3) Dünya Devleri & Küresel Hisse Senetleri (22 Global Companies)
    4) Canlı Döviz, Altın, Gümüş & Kripto Tablosu (22 Currencies, Gold & Commodities)
    5) Türkiye İlleri Canlı Hava Durumu (30 Major Turkish Cities)
    """
    now = time.time()
    if _widgets_cache["data"] and (now - _widgets_cache["timestamp"] < 600):
        return _widgets_cache["data"]

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_lig = ex.submit(_fetch_super_lig_standings)
        f_stocks = ex.submit(_fetch_stocks_and_commodities)
        f_fx = ex.submit(_fetch_fx_rates)
        f_weather = ex.submit(_fetch_turkish_cities_weather)

        super_lig = f_lig.result()
        stocks_pack = f_stocks.result()
        fx = f_fx.result()
        weather = f_weather.result()

    usd_try = fx["usd_try"]
    eur_try = fx["eur_try"]
    gbp_try = fx["gbp_try"]
    chf_try = fx["chf_try"]
    cad_try = fx["cad_try"]
    aud_try = fx["aud_try"]
    jpy100_try = fx["jpy100_try"]
    sar_try = fx["sar_try"]
    azn_try = fx["azn_try"]
    rub_try = fx["rub_try"]

    gold_oz, gold_pct = stocks_pack["commodities"]["gold_oz"]
    silver_oz, silver_pct = stocks_pack["commodities"]["silver_oz"]
    btc_usd, btc_pct = stocks_pack["commodities"]["btc_usd"]
    eth_usd, eth_pct = stocks_pack["commodities"]["eth_usd"]
    brent_usd, brent_pct = stocks_pack["commodities"]["brent_usd"]

    gram_altin = (gold_oz / 31.1035) * usd_try
    ceyrek_altin = gram_altin * 1.64
    yarim_altin = ceyrek_altin * 2.0
    tam_altin = ceyrek_altin * 4.0
    cumhuriyet_altin = gram_altin * 6.68
    ata_altin = gram_altin * 6.85
    bilezik_22 = gram_altin * 0.916
    gram_gumus = (silver_oz / 31.1035) * usd_try

    fx_gold_table = [
        {"name": "ABD Doları", "symbol": "USD/TRY", "buy": f"{usd_try * 0.998:,.2f} ₺", "sell": f"{usd_try:,.2f} ₺", "change": "+0.34%", "up": True},
        {"name": "Euro", "symbol": "EUR/TRY", "buy": f"{eur_try * 0.998:,.2f} ₺", "sell": f"{eur_try:,.2f} ₺", "change": "+0.28%", "up": True},
        {"name": "İngiliz Sterlini", "symbol": "GBP/TRY", "buy": f"{gbp_try * 0.998:,.2f} ₺", "sell": f"{gbp_try:,.2f} ₺", "change": "+0.19%", "up": True},
        {"name": "İsviçre Frangı", "symbol": "CHF/TRY", "buy": f"{chf_try * 0.998:,.2f} ₺", "sell": f"{chf_try:,.2f} ₺", "change": "+0.22%", "up": True},
        {"name": "Gram Altın (24K)", "symbol": "GAU/TRY", "buy": f"{gram_altin * 0.997:,.0f} ₺", "sell": f"{gram_altin:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Çeyrek Altın", "symbol": "ÇEYREK", "buy": f"{ceyrek_altin * 0.995:,.0f} ₺", "sell": f"{ceyrek_altin:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Yarım Altın", "symbol": "YARIM", "buy": f"{yarim_altin * 0.995:,.0f} ₺", "sell": f"{yarim_altin:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Tam Altın", "symbol": "TAM", "buy": f"{tam_altin * 0.995:,.0f} ₺", "sell": f"{tam_altin:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Cumhuriyet Altını", "symbol": "CUMHURİYET", "buy": f"{cumhuriyet_altin * 0.995:,.0f} ₺", "sell": f"{cumhuriyet_altin:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Ata Altın", "symbol": "ATA", "buy": f"{ata_altin * 0.995:,.0f} ₺", "sell": f"{ata_altin:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "22 Ayar Bilezik", "symbol": "22 AYAR", "buy": f"{bilezik_22 * 0.994:,.0f} ₺", "sell": f"{bilezik_22:,.0f} ₺", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Ons Altın ($)", "symbol": "XAU/USD", "buy": f"${gold_oz:,.0f}", "sell": f"${gold_oz * 1.001:,.0f}", "change": f"{gold_pct:+.2f}%", "up": gold_pct >= 0},
        {"name": "Gram Gümüş", "symbol": "XAG/TRY", "buy": f"{gram_gumus * 0.995:,.2f} ₺", "sell": f"{gram_gumus:,.2f} ₺", "change": f"{silver_pct:+.2f}%", "up": silver_pct >= 0},
        {"name": "Ons Gümüş ($)", "symbol": "XAG/USD", "buy": f"${silver_oz:,.2f}", "sell": f"${silver_oz * 1.002:,.2f}", "change": f"{silver_pct:+.2f}%", "up": silver_pct >= 0},
        {"name": "Kanada Doları", "symbol": "CAD/TRY", "buy": f"{cad_try * 0.997:,.2f} ₺", "sell": f"{cad_try:,.2f} ₺", "change": "+0.15%", "up": True},
        {"name": "Avustralya Doları", "symbol": "AUD/TRY", "buy": f"{aud_try * 0.997:,.2f} ₺", "sell": f"{aud_try:,.2f} ₺", "change": "+0.18%", "up": True},
        {"name": "100 Japon Yeni", "symbol": "JPY/TRY", "buy": f"{jpy100_try * 0.997:,.2f} ₺", "sell": f"{jpy100_try:,.2f} ₺", "change": "-0.12%", "up": False},
        {"name": "Azerbaycan Manatı", "symbol": "AZN/TRY", "buy": f"{azn_try * 0.997:,.2f} ₺", "sell": f"{azn_try:,.2f} ₺", "change": "+0.31%", "up": True},
        {"name": "Suudi Riyali", "symbol": "SAR/TRY", "buy": f"{sar_try * 0.997:,.2f} ₺", "sell": f"{sar_try:,.2f} ₺", "change": "+0.33%", "up": True},
        {"name": "Bitcoin ($)", "symbol": "BTC/USD", "buy": f"${btc_usd:,.0f}", "sell": f"${btc_usd:,.0f}", "change": f"{btc_pct:+.2f}%", "up": btc_pct >= 0},
        {"name": "Ethereum ($)", "symbol": "ETH/USD", "buy": f"${eth_usd:,.0f}", "sell": f"${eth_usd:,.0f}", "change": f"{eth_pct:+.2f}%", "up": eth_pct >= 0},
        {"name": "Brent Petrol ($)", "symbol": "BRENT", "buy": f"${brent_usd:,.2f}", "sell": f"${brent_usd:,.2f}", "change": f"{brent_pct:+.2f}%", "up": brent_pct >= 0},
    ]

    result = {
        "super_lig_table": super_lig,
        "bist_stocks_table": stocks_pack["bist_stocks"],
        "global_stocks_table": stocks_pack["global_stocks"],
        "fx_gold_table": fx_gold_table,
        "turkish_weather_table": weather,
    }
    _widgets_cache["timestamp"] = now
    _widgets_cache["data"] = result
    return result


def get_live_turkish_market_rates() -> list[dict]:
    now = time.time()
    if _market_cache["data"] and (now - _market_cache["timestamp"] < 600):
        return _market_cache["data"]

    widgets = get_sidebar_live_widgets()
    fx_list = widgets["fx_gold_table"]

    market_items = [
        {"label": "DOLAR", "symbol": "USD/TRY", "value": fx_list[0]["sell"], "change": fx_list[0]["change"], "up": True, "query": "dolar"},
        {"label": "EURO", "symbol": "EUR/TRY", "value": fx_list[1]["sell"], "change": fx_list[1]["change"], "up": True, "query": "euro"},
        {"label": "GRAM ALTIN", "symbol": "GAU/TRY", "value": fx_list[4]["sell"], "change": fx_list[4]["change"], "up": fx_list[4]["up"], "query": "altın"},
        {"label": "ÇEYREK ALTIN", "symbol": "ÇEYREK", "value": fx_list[5]["sell"], "change": fx_list[5]["change"], "up": fx_list[5]["up"], "query": "altın"},
        {"label": "STERLİN", "symbol": "GBP/TRY", "value": fx_list[2]["sell"], "change": fx_list[2]["change"], "up": True, "query": "sterlin"},
        {"label": "GÜMÜŞ", "symbol": "XAG/TRY", "value": fx_list[12]["sell"], "change": fx_list[12]["change"], "up": fx_list[12]["up"], "query": "gümüş"},
        {"label": "BITCOIN", "symbol": "BTC/USD", "value": fx_list[19]["sell"], "change": fx_list[19]["change"], "up": fx_list[19]["up"], "query": "bitcoin"},
    ]
    _market_cache["timestamp"] = now
    _market_cache["data"] = market_items
    return market_items
