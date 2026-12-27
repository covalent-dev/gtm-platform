"""People for the world: the name pools, by where the name comes from, and the phone formats.

The workspace is a studio in Lagos selling into Nigeria and Ghana, so its companies and the people
who run them are Nigerian and Ghanaian. Two people are from families that settled in West Africa and
are common in Lagos business: a Lebanese-Nigerian and an Indian-Nigerian. Nothing here is a real
person: the pools are given names and surnames combined by the seed, and every address and number is
built from the company's domain and a number range the carriers actually use.

Phone numbers follow the local mobile format, not a fictional range: `+234` then a network prefix
(803, 805, 806, 810, 813, 814, 816, 703, 706, 708, 802, 809, 818, 909, 902) and seven digits for
Nigeria; `+233` then a network prefix (20, 24, 26, 27, 50, 54, 55, 59) and seven digits for Ghana.
The digits after the prefix come from the seed, so they are stable per person.
"""

from __future__ import annotations

import random

#: Given names, by the tradition they come from. A company's people are drawn mostly from its own
#: country's pools; the two mixed-heritage people are named in the company spec, not drawn here.
FIRST_NAMES = {
    "ng-yoruba": (
        "Adebayo", "Ayodele", "Babatunde", "Bolanle", "Damilola", "Folake", "Folarin", "Funmilayo",
        "Gbenga", "Iyabo", "Kehinde", "Kunle", "Lolade", "Morayo", "Obafemi", "Olumide", "Omotola",
        "Ronke", "Segun", "Shola", "Temilade", "Titi", "Tunde", "Yemi", "Yetunde", "Adebisi",
        "Akin", "Bisi", "Dapo", "Eniola", "Feyi", "Kemi", "Nike", "Simi", "Tayo",
    ),
    "ng-igbo": (
        "Adaeze", "Amaka", "Chidi", "Chinedu", "Chinwe", "Ebuka", "Emeka", "Ifeanyi", "Ifeoma",
        "Kosi", "Ngozi", "Nnamdi", "Nneka", "Obinna", "Ogechi", "Uche", "Uzo", "Ada", "Chiamaka",
        "Ike", "Nkechi", "Obiageli", "Somto", "Tochukwu", "Uchenna",
    ),
    "ng-hausa": (
        "Aisha", "Amina", "Bashir", "Fatima", "Halima", "Hauwa", "Ibrahim", "Kabiru", "Maryam",
        "Musa", "Nasiru", "Sadiq", "Sani", "Usman", "Zainab", "Zubairu",
    ),
    "ng-edo": ("Efosa", "Ese", "Ivie", "Oghenekaro", "Osaro", "Efe", "Onome", "Tare"),
    "ng-coastal": ("Ubong", "Aniekan", "Ekaette", "Bassey", "Ekemini", "Ini", "Mfon", "Emediong"),
    "gh-akan": (
        "Kwame", "Kofi", "Kwesi", "Yaw", "Kojo", "Kwabena", "Kwaku", "Akosua", "Ama", "Adwoa",
        "Abena", "Yaa", "Afia", "Esi", "Akua", "Efua", "Maame", "Nana", "Fiifi", "Adjoa",
    ),
    "gh-ewe-ga": ("Selorm", "Elorm", "Mawuli", "Sena", "Nii", "Naa", "Tetteh", "Kotey", "Ayitey", "Dela"),
}

LAST_NAMES = {
    "ng-yoruba": (
        "Adeyemi", "Adebayo", "Ajayi", "Balogun", "Fashola", "Ogunleye", "Ojo", "Oyelaran", "Oni",
        "Adebisi", "Adesina", "Akinyemi", "Adewale", "Bakare", "Ogunbiyi", "Salami", "Akinwande",
    ),
    "ng-igbo": (
        "Okafor", "Okonkwo", "Eze", "Nwosu", "Nwachukwu", "Chukwu", "Obi", "Umeh", "Onyeka",
        "Ezeani", "Ibe", "Nnaji", "Ogbonna", "Okoro",
    ),
    "ng-hausa": ("Bello", "Abubakar", "Mohammed", "Danjuma", "Yusuf", "Aliyu", "Garba", "Lawal", "Sule"),
    "ng-edo": ("Osagie", "Iyamu", "Eboigbe", "Egharevba", "Obasogie", "Aigbe"),
    "ng-coastal": ("Bassey", "Ekpo", "Etim", "Effiong", "Essien", "Akpan"),
    "gh-akan": (
        "Mensah", "Boateng", "Osei", "Asante", "Owusu", "Appiah", "Agyeman", "Darko", "Adjei",
        "Amoah", "Annan", "Arthur", "Frimpong", "Gyasi", "Nkrumah", "Danquah",
    ),
    "gh-ewe-ga": ("Quaye", "Tetteh", "Lartey", "Quartey", "Sowah", "Addo", "Kotey", "Mensah-Bonsu"),
    "lebanese-nigerian": ("Khoury", "Haddad", "Chalhoub", "Fakhoury", "Sassine", "Bitar", "Nassar", "Azar"),
    "indian-nigerian": ("Raman", "Mehra", "Patel", "Shah", "Rao", "Iyer", "Kulkarni", "Chugani", "Vaswani"),
}

#: The pools a Nigerian company draws from, and a Ghanaian one.
POOLS_NG = ("ng-yoruba", "ng-yoruba", "ng-igbo", "ng-hausa", "ng-edo", "ng-coastal")
POOLS_GH = ("gh-akan", "gh-akan", "gh-ewe-ga")

#: Network prefixes in everyday use, per country. The seven digits after these come from the seed.
MOBILE_PREFIXES = {
    "ng": ("803", "805", "806", "810", "813", "814", "816", "703", "706", "708", "802", "809", "818", "909", "902"),
    "gh": ("20", "24", "26", "27", "50", "54", "55", "59"),
}
CALLING_CODES = {"ng": "+234", "gh": "+233"}

#: Titles the contact step finds, in the order a small studio usually meets them.
TITLES = (
    "Head of Engineering", "CTO", "Engineering Manager", "Founder", "Managing Director",
    "VP Engineering", "Head of Product", "Operations Director", "Chief Operating Officer",
)


def person_name(rng: random.Random, country: str) -> tuple[str, str]:
    """A given name and a surname from the country's own pools."""

    pools = POOLS_GH if country == "gh" else POOLS_NG
    first_pool = rng.choice(pools)
    # The surname usually comes from the same tradition as the given name; sometimes it does not,
    # which is what a Lagos or Accra phone book actually looks like.
    last_pool = first_pool if rng.random() < 0.7 else rng.choice(pools)
    return rng.choice(FIRST_NAMES[first_pool]), rng.choice(LAST_NAMES[last_pool])


def phone(rng: random.Random, country: str) -> str:
    """A mobile number in the local format, e.g. `+234 803 471 2208` or `+233 24 318 7745`."""

    code = CALLING_CODES[country]
    prefix = rng.choice(MOBILE_PREFIXES[country])
    if country == "gh":
        return f"{code} {prefix} {rng.randint(100, 999)} {rng.randint(1000, 9999)}"
    return f"{code} {prefix} {rng.randint(100, 999)} {rng.randint(1000, 9999)}"
