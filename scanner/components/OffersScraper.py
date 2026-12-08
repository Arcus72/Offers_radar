from __future__ import annotations
import time
import html2text
import requests
from bs4 import BeautifulSoup
from schemas.RawOfferData import RawOfferData
from schemas.OfferFormat import FiltersFormat

class OffersScraper:
	SELECTORS = {
	"title": ".bsTssW_nazwa__h1",
	"price": "._7gn6ra_cena__calkowita",
	"basic_params": ".tUiiNa_informacje",
	"detailed_params": ".UsxCgG_dane",
	"description": ".eqrXMG_opisWithZgloszenie",
	"localization": "._CnO5G_info__adres",
	"main_img": ".f3AAma_zdjecieGlowne img",
	"tile_link": ".lEAnAW_link"
	}

	def __init__(self, html: str | bytes, offer_id:str):
		self.soup = BeautifulSoup(html, "html.parser")
		self.offer_id = offer_id
		self.h2t = html2text.HTML2Text()
		self.h2t.ignore_links = True
		self.h2t.ignore_images = True
		self.h2t.body_width = 0

	HEADERS = {
		"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
					  "(KHTML, like Gecko) Chrome/129.0 Safari/537.36",
		"Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
	}

	@classmethod
	def _fetch(cls, url: str, attempts: int = 3) -> bytes | None:
		for attempt in range(1, attempts + 1):
			try:
				response = requests.get(url, headers=cls.HEADERS, timeout=15)
				response.raise_for_status()
				return response.content
			except requests.exceptions.RequestException as e:
				print(f"Request failed (attempt {attempt}/{attempts}): {e}")
				if attempt == attempts:
					return None
				time.sleep(2)

		return None

	@classmethod
	def from_offer_id(cls, offer_id: str | int, attempts: int = 3) -> OffersScraper | None:
		html = cls._fetch(f"https://tabelaofert.pl/oferta/x,{offer_id}", attempts)
		return cls(html, offer_id) if html is not None else None

	@classmethod
	def get_status_code(cls, offer_id: str | int) -> int | None:
		try:
			return requests.get(f"https://tabelaofert.pl/oferta/x,{offer_id}", headers=cls.HEADERS, timeout=15).status_code
		except requests.exceptions.RequestException:
			return None

	@classmethod
	def get_offers(cls, url:str, attempts: int = 3) -> list[str] | None:
		html = cls._fetch(url, attempts)
		if html is None:
			return None

		soup = BeautifulSoup(html, "html.parser")
		link_el = cls.SELECTORS["tile_link"]
		links = soup.select(link_el)
		hrefs = ["https://tabelaofert.pl"+link.get("href") for link in links]
		return hrefs



	def _text(self, key: str) -> str | None:
			element = self.soup.select_one(self.SELECTORS[key])
			if not element:
					return None

			return self.h2t.handle(str(element)).strip()

	def _list(self, key: str) -> str:
			element = self.soup.select_one(self.SELECTORS[key])
			if not element:
					return ""

			return " | ".join(
					" ".join(el.stripped_strings)
					for el in element.find_all(recursive=False)
			)

	def get_main_img_url(self) -> str:
		img = self.soup.select_one(self.SELECTORS["main_img"])
		if img:
			return img.get("src")
		return  ""

	def get_price(self) -> int | None:
		return FiltersFormat.parse_int(self._text("price"))

	def get_all_data(self) -> RawOfferData:

		return {
			"offer_id": self.offer_id,
			"title": self._text("title"),
			"price": self._text("price"),
			"main_img_url": self.get_main_img_url(),
			"unstructured_desc": self.get_description()
		}


	def get_description(self) -> str:
		lines = [
			f"1. Localization: {self._text('localization')}",
			"2. Basic Parameters:",
			f"| {self._list('basic_params')} | ",
			"",
			"3. Detailed Parameters:",
			self._list('detailed_params'),
			"",
			f"4. Description:\n {self._text('description')}\n"
		]

		return "\n".join(lines)

