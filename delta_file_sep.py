import hashlib
from pathlib import Path
from curl_cffi import requests
from parsel import Selector
from lxml import html
from langdetect import detect, DetectorFactory
from datetime import datetime
import time, json, re, hashlib, os, dateparser, pycountry, unicodedata, difflib

from pymongo import MongoClient

DetectorFactory.seed = 0

mongo_config = {
        'host': 'localhost',
        'port': 27017,
        'db_name': 'civitatis'
    }

# Connect to MongoDB
client = MongoClient(mongo_config['host'], mongo_config['port'])
db = client[mongo_config['db_name']]
review_urls_collection = db['review_urls']


def get_pending_url():
    return list(
        review_urls_collection.find({'status': 'pending'}, {'_id': 0, 'source_id': 1, 'url': 1}))


def extract_reviews(html_content,source_id,url):
    tree = html.fromstring(html_content)
    review_nodes = tree.xpath("//div[contains(@class,'container-opinion') and not(ancestor::div[contains(@class,'container-opinion')])]")
    results = []
    for node in review_nodes:
        # Extract review details with flexible XPaths
        author = (node.xpath(".//div[contains(@class,'opi-name')]/text()") or [""])[0].strip()
        review_date = (node.xpath(".//*[contains(@class,'a-opiniones-date')]/text()") or [""])[0].strip()
        if "sep" not in review_date.lower() or "2025" not in review_date:
            continue

        formats = ["%d / %b / %Y", "%b / %d / %Y"]
        for fmt in formats:
            try:
                dt = datetime.strptime(review_date, fmt)
                review_date = dt.strftime("%Y-%m-%d")
                break  # Successfully parsed
            except ValueError:
                continue
        else:
            # Could not parse date
            print(f"Could not parse date: {review_date}")
            continue
        # country = " ".join(node.xpath(".//p[contains(@class,'opi-location')]/text()")).strip()
        country_el = node.xpath('.//div[contains(@class,"container-flag")]/p')
        if country_el:
            raw_country = country_el[0].text_content().strip()  # get the first element text
        else:
            raw_country = None

        if raw_country:
            # Extract the last part (after comma)
            country_part = raw_country.split(',')[-1].strip()

            # Remove accents and normalize
            country_part = unicodedata.normalize('NFKD', country_part).encode('ASCII', 'ignore').decode('utf-8')
            country_part = country_part.strip().title()

            # 1️⃣ Try direct pycountry lookup
            try:
                country_code = pycountry.countries.lookup(country_part).alpha_2
            except LookupError:
                # 2️⃣ Try fuzzy match
                all_countries = [c.name for c in pycountry.countries]
                match = difflib.get_close_matches(country_part, all_countries, n=1, cutoff=0.7)
                if match:
                    try:
                        country_code = pycountry.countries.lookup(match[0]).alpha_2
                    except LookupError:
                        country_code = None
                else:
                    # 3️⃣ Manual fallbacks
                    manual_map = {
                        "Espana": "ES",
                        "Estados Unidos": "US",
                        "Turkiye": "TR",
                        "Uae": "AE",
                        "Czechia": "CZ",
                        "Viet Nam": "VN"
                    }
                    country_code = manual_map.get(country_part, None)
        else:
            country_code = None

        if raw_country:
            # Extract the last part (after comma) — Civitatis format: "City, Country"
            country_part = raw_country.split(',')[-1].strip()

            # Remove accents (normalize names like México → Mexico)
            country_part = unicodedata.normalize('NFKD', country_part).encode('ASCII', 'ignore').decode('utf-8')
            country_part = country_part.strip().title()

            # 1️⃣ Try direct pycountry lookup
            try:
                country_code = pycountry.countries.lookup(country_part).alpha_2
            except LookupError:
                # 2️⃣ Try fuzzy match
                all_countries = [c.name for c in pycountry.countries]
                match = difflib.get_close_matches(country_part, all_countries, n=1, cutoff=0.7)
                if match:
                    try:
                        country_code = pycountry.countries.lookup(match[0]).alpha_2
                    except LookupError:
                        country_code = None


        # country_val = countries[i] if i < len(countries) else None
        rating_raw_list = node.xpath(
            ".//div[contains(@class,'m-rating')]//span[contains(@class,'m-rating__stars__full')]/span[@class='hide']/text()")
        if rating_raw_list:
            rating_raw = rating_raw_list[0].strip()
        else:
            title_list = node.xpath(
                ".//div[contains(@class,'m-rating')]//span[contains(@class,'m-rating__stars')]/@title")
            if title_list:
                rating_raw = title_list[0].split(":")[-1].strip()
            else:
                rating_raw = ""
        try:
            rating = int(float(rating_raw) / 2)
        except ValueError:
            rating = None

        title = (node.xpath(".//div[contains(@class, 'a-opiniones-type _desktop')]/div/text()") or [""])[0].strip()

        # Extract visible review text (skip hidden translations)
        review_text = " ".join(node.xpath(
            ".//div[contains(@class,'container-opinion-txt')]/p[not(contains(@class,'js-hide'))]/text()")).strip()

        clean_review = re.sub(r'\s+', ' ', review_text).strip()

        # Optionally replace escaped quotes \" with regular quotes "
        clean_review = clean_review.replace('\\"', '"')

        text_for_lang = ((review_text or "") + " ").strip()
        try:
            lang_code = detect(text_for_lang) if text_for_lang else None
        except:
            lang_code = None
        product_id = source_id


        hash_input = (review_text + str(product_id) + title + (author or "")).lower()
        hashkey = hashlib.sha256(hash_input.encode()).hexdigest()
        # Clean up excessive whitespace
        for k, v in {"author": author, "review_date": review_date, "rating": rating, "title": title,
                     "review": review_text}.items():
            if isinstance(v, str):
                v.strip()

        # Skip totally empty reviews
        if any([author, review_date, rating, title, review_text]):
            results.append({
                "source_id":str(source_id),
                "hash":hashkey,
                "scraped_at":datetime.now().strftime("%Y-%m-%d %H:%M"),
                "review_date": review_date,
                "author": author if author else None,
                "country": country_code,
                "title": title if title else None,
                "review": clean_review if clean_review else None,
                "rating": rating if rating else None,
                "lang": lang_code if lang_code else None,
                "url":url
            })

    return results

# def extract_all_reviews(file_path):
#     with open(file_path, "r", encoding="utf-8") as f:
#         tree = html.fromstring(f.read())
#     source_id = 51
#     # Select each individual review block (avoid selecting main containers)
#     review_nodes = tree.xpath("//div[contains(@class,'container-opinion') and not(ancestor::div[contains(@class,'container-opinion')])]")
#
#     results = []
#     for node in review_nodes:
#         # Extract review details with flexible XPaths
#         author = (node.xpath(".//div[contains(@class,'opi-name')]/text()") or [""])[0].strip()
#         review_date = (node.xpath(".//*[contains(@class,'a-opiniones-date')]/text()") or [""])[0].strip()
#         if not (review_date.lower().startswith("sep")):
#             continue
#
#         # country = " ".join(node.xpath(".//p[contains(@class,'opi-location')]/text()")).strip()
#         rating_raw_list = node.xpath(".//div[contains(@class,'m-rating')]//span[contains(@class,'m-rating__stars__full')]/span[@class='hide']/text()")
#         if rating_raw_list:
#             rating_raw = rating_raw_list[0].strip()
#         else:
#             title_list = node.xpath(".//div[contains(@class,'m-rating')]//span[contains(@class,'m-rating__stars')]/@title")
#             if title_list:
#                 rating_raw = title_list[0].split(":")[-1].strip()
#             else:
#                 rating_raw = ""
#         try:
#             rating = int(float(rating_raw) / 2)
#         except ValueError:
#             rating = None
#
#         title = (node.xpath(".//div[contains(@class, 'a-opiniones-type _desktop')]/div/text()") or [""])[0].strip()
#
#         # Extract visible review text (skip hidden translations)
#         review_text = " ".join(node.xpath(".//div[contains(@class,'container-opinion-txt')]/p[not(contains(@class,'js-hide'))]/text()")).strip()
#         product_id = source_id
#         # hash_input = (review_text + product_id + title + (author or "")).lower()
#         # hashkey = hashlib.sha256(hash_input.encode()).hexdigest()
#         # Clean up excessive whitespace
#         for k, v in {"author": author, "review_date": review_date,  "rating": rating, "title": title, "review": review_text}.items():
#             if isinstance(v, str):
#                 v.strip()
#
#         # Skip totally empty reviews
#         if any([author, review_date, rating, title, review_text]):
#             results.append({
#                 "author": author,
#                 "review_date": review_date,
#                 # "country": country,
#                 "rating": rating,
#                 "title": title,
#                 "review": review_text
#             })
#
#     return results


# # === Usage ===
# if __name__ == "__main__":
#     file_path = "bf4657ee05827b177d2347daea1886ae.html"
#     reviews = extract_all_reviews(file_path)
#     print(json.dumps(reviews, indent=4, ensure_ascii=False))


if __name__ == '__main__':
    pending_data = get_pending_url()

    cookies = {
        'aid': '666',
        'currency': 'USD',
        'optimizelyTestABOrigin': '{"PDP_mobile":"web","PDP_desktop":"feature","PLP_mobile":"web","PLP_desktop":"web","HOME_mobile":"web","HOME_desktop":"web","CHK01_mobile":"web","CHK01_desktop":null,"CHK02_mobile":"feature","CHK02_desktop":"feature","CHK03_mobile":"feature","CHK03_desktop":"feature","TYP_mobile":null,"TYP_desktop":null,"WISHLIST_mobile":null,"WISHLIST_desktop":null,"BOOKINGS_mobile":null,"BOOKINGS_desktop":null,"ACCOUNT_mobile":null,"ACCOUNT_desktop":null,"SEARCH-RESULTS_mobile":null,"SEARCH-RESULTS_desktop":null}',
        'trafficSegment': '{"PDP_mobile":1,"PDP_desktop":3,"PLP_mobile":1,"PLP_desktop":1,"HOME_mobile":2,"HOME_desktop":2,"CHK01_mobile":1,"CHK01_desktop":0,"CHK02_mobile":0,"CHK02_desktop":0,"CHK03_mobile":0,"CHK03_desktop":0,"TYP_mobile":0,"TYP_desktop":0,"WISHLIST_mobile":0,"WISHLIST_desktop":0,"BOOKINGS_mobile":0,"BOOKINGS_desktop":0,"ACCOUNT_mobile":0,"ACCOUNT_desktop":0,"SEARCH-RESULTS_mobile":0,"SEARCH-RESULTS_desktop":0}',
        'optimizelyUserId': '5g3uyvjk4',
        'selectedFeatureTestAB': '{"HOME_mobile":null,"HOME_desktop":null,"PDP_mobile":null,"PDP_desktop":null,"PLP_mobile":null,"PLP_desktop":null,"CHK01_mobile":null,"CHK01_desktop":null,"CHK02_mobile":null,"CHK02_desktop":null,"CHK03_mobile":null,"CHK03_desktop":null,"TYP_mobile":null,"TYP_desktop":null,"WISHLIST_mobile":null,"WISHLIST_desktop":null,"BOOKINGS_mobile":null,"BOOKINGS_desktop":null,"ACCOUNT_mobile":null,"ACCOUNT_desktop":null,"SEARCH-RESULTS_mobile":null,"SEARCH-RESULTS_desktop":null}',
        'PHPSESSID': 'piiqmj3qk044mlj0oi7s7hevo6',
        'didomi_token': 'eyJ1c2VyX2lkIjoiMTk5YzJmZDEtZWUxZS02NmY4LTgwZTktY2NjMDYxZDkyNTllIiwiY3JlYXRlZCI6IjIwMjUtMTAtMDhUMDg6NDM6MTIuNDgxWiIsInVwZGF0ZWQiOiIyMDI1LTEwLTA4VDA4OjQzOjU4LjQ4N1oiLCJ2ZW5kb3JzIjp7ImVuYWJsZWQiOlsiZ29vZ2xlIiwiYzpnb29nbGVhbmEtNFRYbkppZ1IiLCJjOmh1YnNwb3QiLCJjOmFtcGxpdHVkZSIsImM6YmluZy1hZHMiLCJjOmhvdGphciIsImM6bmV3LXJlbGljIiwiYzphZGdyYXZpdHkiLCJjOmNpdml0YXRpcy05MkQzY3pkYiIsImM6ZmFjZWJvb2stUDNnQXgzcUQiLCJjOnRpa3Rvay1LWkFVUUxaOSIsImM6Y29udGVudHNxdWFyZSIsImM6bWljcm9zb2Z0IiwiYzpwaW50ZXJlc3QiLCJjOm9wdGltaXplbHktaTRSOVRhd3IiLCJjOmJyYXplLXhHUVVSNmRtIiwiYzpzbmFwY2hhdC1iYWNtZ0t4OCIsImM6c21vb3QtSHFKMjl6RkoiLCJjOnNvamVybmluYy0yeHBjR1A2TSJdfSwicHVycG9zZXMiOnsiZW5hYmxlZCI6WyJkZXZpY2VfY2hhcmFjdGVyaXN0aWNzIiwiZ2VvbG9jYXRpb25fZGF0YSIsImdlb19hZHMiLCJnZW9fbWFya2V0aW5nX3N0dWRpZXMiXX0sInZlbmRvcnNfbGkiOnsiZW5hYmxlZCI6WyJjOmJyYXplLXhHUVVSNmRtIiwiYzpzbmFwY2hhdC1iYWNtZ0t4OCJdfSwicHVycG9zZXNfbGkiOnsiZW5hYmxlZCI6WyJkZXZpY2VfY2hhcmFjdGVyaXN0aWNzIiwiZ2VvbG9jYXRpb25fZGF0YSIsImdlb19hZHMiXX0sInZlcnNpb24iOjJ9',
        'euconsent-v2': 'CQY-J8AQY-J8AAHABBENB_FsAP_gAEPgAAAAGMwCQAIAAZABKACoAGQAWwBCALzAYyAAAAQcABgACC6RIADAAEF0igAGAAILpBAAMAAQXSAA.f_wACHwAAAAA',
        '_ga': 'GA1.1.566893515.1759913021',
        '_gcl_au': '1.1.1833466646.1759913039',
        'OptimizeEnabled': 'false',
        '_cs_c': '0',
        '_cs_cvars': '%7B%222%22%3A%5B%22page.channel%22%2C%22organico%22%5D%2C%223%22%3A%5B%22navigation_type%22%2C%22usuario%22%5D%2C%226%22%3A%5B%22user_civitatisID%22%2C%221759913010688047%22%5D%7D',
        'FPID': 'FPID2.2.NzpqFMnKQiD12B11MUNzqSQRBMffq4qNcZA0HBdAZ3o%3D.1759913021',
        'FPLC': 'jFW2RwS3Q250TYXNLDVP6sUSOxkFY8rzIUPRmTXRQyY0ReEbbfs27cLkPfjqYFOXswLuGAbONyOYoJU6dDYugt1%2FnuSfmrLL8%2FoMqDrnwGrIrWQUj%2FlIVC4ozaLBZQ%3D%3D',
        'optimizelySession': '0',
        'ab.storage.deviceId.a19bd333-6b8c-44ef-ac48-ce61770091d3': 'g%3A9ba72d1e-d687-3846-7184-c279ee9eda93%7Ce%3Aundefined%7Cc%3A1759916623602%7Cl%3A1759926277235',
        'civ_lang': 'es',
        '_uetsid': '4d38fcc0a42b11f0bf7b89f930d82f39|gtofha|2|fzz|0|2107',
        '_uetvid': '4d3911b0a42b11f0ba8adf734f8d610c|11apljp|1759927819413|4|1|bat.bing.com/p/insights/c/b',
        'cto_bundle': 'W9WkEF8yM1o2MUhqVmxXZHhFQkZqOWV6TW96Y0xXcnBLb1EyclJoMUkzUnglMkZKZFBRanBSc0draTlBRnlEQkVCQUNnTGklMkZuQVVGbkJMZnY2T0Q3R3g4aHg3aElOVzhzaiUyQjBZd0N2d3dyaVRtZlJDUyUyQnolMkJCYmQxOFlqc0ZPMDE4VUJVb1M4ajVqb0olMkJGYUxoV1g2RyUyQk82b3BBciUyRkt2cXR2SjFsRXVrJTJCOG1mcGpwQlRyTWVwdUs4UCUyQiUyQmpMSEVieTEzT2NUSFR3aHNTUzNkaFJCTzFPJTJGMmkycGRBJTNEJTNE',
        '__rtbh.lid': '%7B%22eventType%22%3A%22lid%22%2C%22id%22%3A%22syYtiXATGmRHuTGPg03O%22%2C%22expiryDate%22%3A%222026-10-08T12%3A51%3A26.186Z%22%7D',
        '_ga_216706797': 'GS2.1.s1759926278$o2$g1$t1759927886$j54$l0$h1557112088',
        'ab.storage.sessionId.a19bd333-6b8c-44ef-ac48-ce61770091d3': 'g%3A28210644-cf5b-963e-473b-754026e4d35d%7Ce%3A1759929686326%7Cc%3A1759926277220%7Cl%3A1759927886326',
        '_ga_QJQ54CTKPM': 'GS2.1.s1759926276$o3$g1$t1759927888$j51$l0$h0',
        '_cs_id': 'f57b307a-c97b-a35b-b1b0-19d506867c1f.1759913039.3.1759927888.1759926279.1756462396.1794077039429.1.x',
        '_cs_s': '8.0.U.9.1759929688160',
    }

    headers = {
        'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
        'accept-language': 'en-US,en;q=0.9',
        'cache-control': 'no-cache',
        'pragma': 'no-cache',
        'priority': 'u=0, i',
        'sec-ch-ua': '"Chromium";v="140", "Not=A?Brand";v="24", "Google Chrome";v="140"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'sec-fetch-dest': 'document',
        'sec-fetch-mode': 'navigate',
        'sec-fetch-site': 'none',
        'sec-fetch-user': '?1',
        'upgrade-insecure-requests': '1',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36',
        # 'cookie': 'aid=666; currency=USD; optimizelyTestABOrigin={"PDP_mobile":"web","PDP_desktop":"feature","PLP_mobile":"web","PLP_desktop":"web","HOME_mobile":"web","HOME_desktop":"web","CHK01_mobile":"web","CHK01_desktop":null,"CHK02_mobile":"feature","CHK02_desktop":"feature","CHK03_mobile":"feature","CHK03_desktop":"feature","TYP_mobile":null,"TYP_desktop":null,"WISHLIST_mobile":null,"WISHLIST_desktop":null,"BOOKINGS_mobile":null,"BOOKINGS_desktop":null,"ACCOUNT_mobile":null,"ACCOUNT_desktop":null,"SEARCH-RESULTS_mobile":null,"SEARCH-RESULTS_desktop":null}; trafficSegment={"PDP_mobile":1,"PDP_desktop":3,"PLP_mobile":1,"PLP_desktop":1,"HOME_mobile":2,"HOME_desktop":2,"CHK01_mobile":1,"CHK01_desktop":0,"CHK02_mobile":0,"CHK02_desktop":0,"CHK03_mobile":0,"CHK03_desktop":0,"TYP_mobile":0,"TYP_desktop":0,"WISHLIST_mobile":0,"WISHLIST_desktop":0,"BOOKINGS_mobile":0,"BOOKINGS_desktop":0,"ACCOUNT_mobile":0,"ACCOUNT_desktop":0,"SEARCH-RESULTS_mobile":0,"SEARCH-RESULTS_desktop":0}; optimizelyUserId=5g3uyvjk4; selectedFeatureTestAB={"HOME_mobile":null,"HOME_desktop":null,"PDP_mobile":null,"PDP_desktop":null,"PLP_mobile":null,"PLP_desktop":null,"CHK01_mobile":null,"CHK01_desktop":null,"CHK02_mobile":null,"CHK02_desktop":null,"CHK03_mobile":null,"CHK03_desktop":null,"TYP_mobile":null,"TYP_desktop":null,"WISHLIST_mobile":null,"WISHLIST_desktop":null,"BOOKINGS_mobile":null,"BOOKINGS_desktop":null,"ACCOUNT_mobile":null,"ACCOUNT_desktop":null,"SEARCH-RESULTS_mobile":null,"SEARCH-RESULTS_desktop":null}; PHPSESSID=piiqmj3qk044mlj0oi7s7hevo6; didomi_token=eyJ1c2VyX2lkIjoiMTk5YzJmZDEtZWUxZS02NmY4LTgwZTktY2NjMDYxZDkyNTllIiwiY3JlYXRlZCI6IjIwMjUtMTAtMDhUMDg6NDM6MTIuNDgxWiIsInVwZGF0ZWQiOiIyMDI1LTEwLTA4VDA4OjQzOjU4LjQ4N1oiLCJ2ZW5kb3JzIjp7ImVuYWJsZWQiOlsiZ29vZ2xlIiwiYzpnb29nbGVhbmEtNFRYbkppZ1IiLCJjOmh1YnNwb3QiLCJjOmFtcGxpdHVkZSIsImM6YmluZy1hZHMiLCJjOmhvdGphciIsImM6bmV3LXJlbGljIiwiYzphZGdyYXZpdHkiLCJjOmNpdml0YXRpcy05MkQzY3pkYiIsImM6ZmFjZWJvb2stUDNnQXgzcUQiLCJjOnRpa3Rvay1LWkFVUUxaOSIsImM6Y29udGVudHNxdWFyZSIsImM6bWljcm9zb2Z0IiwiYzpwaW50ZXJlc3QiLCJjOm9wdGltaXplbHktaTRSOVRhd3IiLCJjOmJyYXplLXhHUVVSNmRtIiwiYzpzbmFwY2hhdC1iYWNtZ0t4OCIsImM6c21vb3QtSHFKMjl6RkoiLCJjOnNvamVybmluYy0yeHBjR1A2TSJdfSwicHVycG9zZXMiOnsiZW5hYmxlZCI6WyJkZXZpY2VfY2hhcmFjdGVyaXN0aWNzIiwiZ2VvbG9jYXRpb25fZGF0YSIsImdlb19hZHMiLCJnZW9fbWFya2V0aW5nX3N0dWRpZXMiXX0sInZlbmRvcnNfbGkiOnsiZW5hYmxlZCI6WyJjOmJyYXplLXhHUVVSNmRtIiwiYzpzbmFwY2hhdC1iYWNtZ0t4OCJdfSwicHVycG9zZXNfbGkiOnsiZW5hYmxlZCI6WyJkZXZpY2VfY2hhcmFjdGVyaXN0aWNzIiwiZ2VvbG9jYXRpb25fZGF0YSIsImdlb19hZHMiXX0sInZlcnNpb24iOjJ9; euconsent-v2=CQY-J8AQY-J8AAHABBENB_FsAP_gAEPgAAAAGMwCQAIAAZABKACoAGQAWwBCALzAYyAAAAQcABgACC6RIADAAEF0igAGAAILpBAAMAAQXSAA.f_wACHwAAAAA; _ga=GA1.1.566893515.1759913021; _gcl_au=1.1.1833466646.1759913039; OptimizeEnabled=false; _cs_c=0; _cs_cvars=%7B%222%22%3A%5B%22page.channel%22%2C%22organico%22%5D%2C%223%22%3A%5B%22navigation_type%22%2C%22usuario%22%5D%2C%226%22%3A%5B%22user_civitatisID%22%2C%221759913010688047%22%5D%7D; FPID=FPID2.2.NzpqFMnKQiD12B11MUNzqSQRBMffq4qNcZA0HBdAZ3o%3D.1759913021; FPLC=jFW2RwS3Q250TYXNLDVP6sUSOxkFY8rzIUPRmTXRQyY0ReEbbfs27cLkPfjqYFOXswLuGAbONyOYoJU6dDYugt1%2FnuSfmrLL8%2FoMqDrnwGrIrWQUj%2FlIVC4ozaLBZQ%3D%3D; optimizelySession=0; ab.storage.deviceId.a19bd333-6b8c-44ef-ac48-ce61770091d3=g%3A9ba72d1e-d687-3846-7184-c279ee9eda93%7Ce%3Aundefined%7Cc%3A1759916623602%7Cl%3A1759926277235; civ_lang=es; _uetsid=4d38fcc0a42b11f0bf7b89f930d82f39|gtofha|2|fzz|0|2107; _uetvid=4d3911b0a42b11f0ba8adf734f8d610c|11apljp|1759927819413|4|1|bat.bing.com/p/insights/c/b; cto_bundle=W9WkEF8yM1o2MUhqVmxXZHhFQkZqOWV6TW96Y0xXcnBLb1EyclJoMUkzUnglMkZKZFBRanBSc0draTlBRnlEQkVCQUNnTGklMkZuQVVGbkJMZnY2T0Q3R3g4aHg3aElOVzhzaiUyQjBZd0N2d3dyaVRtZlJDUyUyQnolMkJCYmQxOFlqc0ZPMDE4VUJVb1M4ajVqb0olMkJGYUxoV1g2RyUyQk82b3BBciUyRkt2cXR2SjFsRXVrJTJCOG1mcGpwQlRyTWVwdUs4UCUyQiUyQmpMSEVieTEzT2NUSFR3aHNTUzNkaFJCTzFPJTJGMmkycGRBJTNEJTNE; __rtbh.lid=%7B%22eventType%22%3A%22lid%22%2C%22id%22%3A%22syYtiXATGmRHuTGPg03O%22%2C%22expiryDate%22%3A%222026-10-08T12%3A51%3A26.186Z%22%7D; _ga_216706797=GS2.1.s1759926278$o2$g1$t1759927886$j54$l0$h1557112088; ab.storage.sessionId.a19bd333-6b8c-44ef-ac48-ce61770091d3=g%3A28210644-cf5b-963e-473b-754026e4d35d%7Ce%3A1759929686326%7Cc%3A1759926277220%7Cl%3A1759927886326; _ga_QJQ54CTKPM=GS2.1.s1759926276$o3$g1$t1759927888$j51$l0$h0; _cs_id=f57b307a-c97b-a35b-b1b0-19d506867c1f.1759913039.3.1759927888.1759926279.1756462396.1794077039429.1.x; _cs_s=8.0.U.9.1759929688160',
    }

    final_results = []
    for idx, data in enumerate(pending_data,start=1):
        # Define folder for saving pages
        source_id = data["source_id"]
        url = data["url"]
        save_folder = Path(f"page_save/{source_id}")
        save_folder.mkdir(parents=True, exist_ok=True)

        # First page file path
        file_path = save_folder / f"page_1.html"

        if file_path.exists():
            print(f"📄 File exists: {file_path}. Reading only.")
            with open(file_path, "r", encoding="utf-8") as f:
                html_content = f.read()
        else:
            response = requests.get(url, headers=headers,impersonate='edge')
            html_content = response.text
            print("response::::",response)
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(html_content)
            print(f"💾 Saved: {file_path}")

        # Extract reviews from the first page
        reviews_list = extract_reviews(html_content,source_id, url)

        # Check for pagination
        selector = Selector(text=html_content)
        spans = selector.xpath('//div[@class="o-pagination__center"]/span')

        if spans:
            last_span = spans[-1]
            total_page_no = last_span.xpath('./@data-page').get()
            print("✅ Total pages:", total_page_no)

            # Loop through remaining pages
            for page in range(2, int(total_page_no) + 1):
                page_file = save_folder / f"page_{page}.html"

                if page_file.exists():
                    print(f"📄 File exists: {page_file}. Reading only.")
                    with open(page_file, "r", encoding="utf-8") as f:
                        html_content = f.read()
                else:
                    page_url = f"{url}/{page}"
                    print("page_url::::", page_url)
                    page_response = requests.get(page_url, headers=headers,impersonate='edge')
                    print(page_response)
                    html_content = page_response.text
                    with open(page_file, "w", encoding="utf-8") as f:
                        f.write(html_content)
                    print(f"💾 Saved: {page_file}")

                # if html_content.strip():
                    reviews_list.extend(extract_reviews(html_content,source_id, url))
                # else:
                #     print(f"⚠️ Page {page} is empty. Skipping.")

        else:
            print("⚠️ No pagination spans found. Extracted reviews from first page only.")

        # Append results
        final_results.append({
            "id": idx,
            "url": url,
            "reviews": reviews_list
        })
        print(final_results)

    # Save final results
    with open("new_delta_data_sep.json", "w", encoding="utf-8") as f:
        json.dump(final_results, f, indent=4, ensure_ascii=False)


