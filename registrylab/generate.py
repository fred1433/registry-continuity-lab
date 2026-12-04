"""Deterministic generator of a fictional pedigree registry, written into a
local MongoDB as documents shaped the way a document store tends to hold
them: embedded transfers, embedded kennel, camelCase fields, ObjectIds.
Every name, email, microchip and payment reference is fictional."""
import random
import string
import struct
from datetime import datetime, timedelta, timezone

from bson import ObjectId

from .services import mongo

FIRST = ["Amelia", "Oliver", "Isla", "Harry", "Freya", "George", "Ava", "Noah", "Ivy", "Arthur", "Rosie",
         "Leo", "Florence", "Oscar", "Evie", "Alfie", "Matilda", "Theo", "Esme", "Finn", "Hazel", "Jude",
         "Martha", "Rory", "Elsie", "Hugo", "Nancy", "Ezra", "Mabel", "Felix", "Iris", "Callum", "Bea"]
LAST = ["Ashby", "Bramwell", "Carver", "Dunmore", "Ellery", "Fairley", "Garrow", "Hartley", "Ingram",
        "Jessop", "Kendrick", "Lister", "Marlow", "Northcott", "Oakes", "Pemberton", "Quarry", "Radley",
        "Sefton", "Thursby", "Upton", "Vane", "Whitlock", "Yardley", "Alcott", "Brierley", "Coulter"]
KENNELS = ["Brackenfold", "Calder", "Fenmoor", "Harrowgate", "Kestrelmere", "Larkspur", "Millbeck",
           "Netherby", "Orchardine", "Quillon", "Ravensholt", "Saltmarsh", "Thornbury", "Westerdale",
           "Yewcroft", "Ambleside", "Birchanger", "Corriemoor", "Dovecote", "Elmstead"]
DOG_NAMES = ["Ember", "Sloe", "Wren", "Bracken", "Juniper", "Flint", "Clover", "Moss", "Rowan", "Sorrel",
             "Tansy", "Hollis", "Pepper", "Briar", "Fennel", "Otter", "Linnet", "Corrie", "Sable", "Teasel",
             "Quince", "Dune", "Heather", "Bramble", "Skye", "Tarn", "Burnet", "Yarrow", "Kite", "Merle"]
BREEDS = ["Labrador Retriever", "Border Collie", "Cocker Spaniel", "French Bulldog", "Golden Retriever",
          "Miniature Dachshund", "Whippet", "Cavalier King Charles Spaniel"]

START = datetime(2023, 5, 1, tzinfo=timezone.utc)
END = datetime(2026, 11, 28, tzinfo=timezone.utc)
ENTITY_CODE = {"users": 1, "dogs": 2, "litters": 3, "payments": 4, "audit": 5}


class Ids:
    """ObjectIds built from the record's own timestamp, so _id order is
    creation order, exactly as with real ObjectIds."""

    def __init__(self):
        self.counter = 0

    def make(self, entity, at):
        self.counter += 1
        return ObjectId(struct.pack(">I", int(at.timestamp())) + bytes([ENTITY_CODE[entity]])
                        + self.counter.to_bytes(7, "big"))


def _sec(dt):
    return dt.replace(microsecond=0)


def _between(rng, a, b):
    if b <= a:
        return a
    return _sec(a + timedelta(seconds=rng.randint(0, int((b - a).total_seconds()))))


def _token(rng, n, alphabet=string.ascii_letters + string.digits):
    return "".join(rng.choice(alphabet) for _ in range(n))


def build(cfg):
    d = cfg["data"]
    rng = random.Random(d["seed"])
    ids = Ids()
    users, dogs, litters, payments, audit = [], [], [], [], []

    # Owners
    created = sorted(_between(rng, START, END - timedelta(days=60)) for _ in range(d["owners"]))
    kennels = iter(rng.sample(KENNELS, len(KENNELS)))
    for i, at in enumerate(created):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        breeder = rng.random() < 0.3
        kennel = None
        if breeder:
            name = next(kennels, None) or ("%s %s" % (last, rng.choice(["Hall", "Fold", "Rise", "Lea"])))
            kennel = {"name": name, "affix": name.split()[0], "approved": rng.random() < 0.6}
        u = {"_id": ids.make("users", at), "email": "%s.%s%d@example.test" % (first.lower(), last.lower(), i),
             "fullName": "%s %s" % (first, last), "kennel": kennel,
             "passwordHash": "$2b$10$" + _token(rng, 53, string.ascii_letters + string.digits + "./"),
             "ssoSubject": ("sso-%021d" % rng.randrange(10**20)) if rng.random() < 0.3 else None,
             "stripeCustomerId": "cus_test_" + _token(rng, 14),
             "connectedAccount": ("acct_test_" + _token(rng, 16)) if kennel and kennel["approved"] else None,
             "currency": rng.choices(["GBP", "USD", "EUR"], [85, 10, 5])[0],
             "createdAt": at}
        users.append(u)
        audit.append(("owner.created", at, u["_id"], "owner", u["_id"]))
    breeders = [u for u in users if u["kennel"]]

    def add_payment(owner, at, purpose, amount, reference, connected=None):
        p = {"_id": ids.make("payments", at), "userId": owner["_id"], "amountMinor": amount,
             "currency": owner["currency"], "purpose": purpose, "providerRef": "pi_test_" + _token(rng, 24),
             "connectedAccount": connected, "reference": reference,
             "status": "refunded" if rng.random() < 0.02 else "succeeded", "createdAt": at}
        payments.append(p)
        audit.append(("payment." + p["status"], at, owner["_id"], "payment", p["_id"]))
        return p

    chips = set()

    def chip():
        while True:
            c = "999" + "%012d" % rng.randrange(10**12)   # 999: test transponder range
            if c not in chips:
                chips.add(c)
                return c

    reg_counter = [10000]

    def new_dog(name, breed, sex, born, owner, created_at, sire=None, dam=None, litter=None):
        reg_counter[0] += rng.randint(1, 4)
        doc = {"_id": ids.make("dogs", created_at), "regNo": "FX-%s-%05d" % (str(created_at.year)[2:], reg_counter[0]),
               "name": name, "breed": breed, "sex": sex, "dob": born, "microchip": chip(),
               "sireId": sire["_id"] if sire else None, "damId": dam["_id"] if dam else None,
               "litterId": litter["_id"] if litter else None, "ownerId": owner["_id"], "breederId": owner["_id"],
               "transfers": [], "documents": [], "createdAt": created_at}
        doc["documents"].append({"kind": "certificate", "path": "/certificates/%s" % doc["_id"]})
        dogs.append(doc)
        audit.append(("dog.registered", created_at, owner["_id"], "dog", doc["_id"]))
        return doc

    # Founders, onboarded from earlier paper or other registries
    for _ in range(d["founder_dogs"]):
        owner = rng.choice(breeders)
        born = _between(rng, datetime(2015, 1, 1, tzinfo=timezone.utc), datetime(2022, 6, 1, tzinfo=timezone.utc))
        born = born.replace(hour=0, minute=0, second=0)
        new_dog("%s %s" % (owner["kennel"]["affix"], rng.choice(DOG_NAMES)), rng.choice(BREEDS),
                rng.choice("MF"), born, owner, _between(rng, owner["createdAt"], owner["createdAt"] + timedelta(days=90)))

    users_by_id = {u["_id"]: u for u in users}

    def transfer(dog, to, at, fee=True):
        code = "TR-" + _token(rng, 8, string.ascii_uppercase + string.digits)
        dog["transfers"].append({"from": dog["ownerId"], "to": to["_id"], "at": at, "code": code})
        prev = users_by_id[dog["ownerId"]]
        dog["ownerId"] = to["_id"]
        audit.append(("dog.transferred", at, to["_id"], "dog", dog["_id"]))
        if fee:
            add_payment(to, at, "ownership_transfer", 1500, code, prev.get("connectedAccount"))

    # Litters until the target volume is reached
    guard = 0
    while len(dogs) < d["dogs_target"] and guard < 20000:
        guard += 1
        dam = rng.choice([x for x in dogs if x["sex"] == "F"])
        breeder = users_by_id[dam["ownerId"]]
        if not breeder["kennel"]:
            continue
        earliest = max(dam["dob"] + timedelta(days=730), breeder["createdAt"])
        latest = min(dam["dob"] + timedelta(days=8 * 365), END - timedelta(days=90))
        if earliest >= latest:
            continue
        whelped = _between(rng, earliest, latest).replace(hour=0, minute=0, second=0)
        sires = [x for x in dogs if x["sex"] == "M" and x["breed"] == dam["breed"]
                 and x["dob"] + timedelta(days=550) <= whelped and x["_id"] not in (dam["sireId"], dam["damId"])
                 and dam["_id"] not in (x["sireId"], x["damId"])]
        if not sires:
            continue
        sire = rng.choice(sires)
        lit_at = _between(rng, whelped + timedelta(days=20), whelped + timedelta(days=60))
        litter = {"_id": ids.make("litters", lit_at), "breederId": breeder["_id"], "sireId": sire["_id"],
                  "damId": dam["_id"], "whelpedOn": whelped, "createdAt": lit_at}
        litters.append(litter)
        audit.append(("litter.registered", lit_at, breeder["_id"], "litter", litter["_id"]))
        size = rng.randint(3, 7)
        add_payment(breeder, lit_at, "litter_registration", 2950 + 450 * size, str(litter["_id"]))
        for _ in range(size):
            pup = new_dog("%s %s" % (breeder["kennel"]["affix"], rng.choice(DOG_NAMES)), dam["breed"],
                          rng.choice("MF"), whelped, breeder, lit_at, sire, dam, litter)
            if rng.random() < 0.72:
                when = _between(rng, max(whelped + timedelta(days=56), lit_at + timedelta(days=1)),
                                max(whelped + timedelta(days=100), lit_at + timedelta(days=2)))
                buyers = [u for u in users if u["_id"] != breeder["_id"] and u["createdAt"] <= when]
                if when < END and buyers:
                    transfer(pup, rng.choice(buyers), when)
                    if rng.random() < 0.28:
                        when2 = _between(rng, when + timedelta(days=150), when + timedelta(days=700))
                        buyers2 = [u for u in users if u["_id"] != pup["ownerId"] and u["createdAt"] <= when2]
                        if when2 < END and buyers2:
                            transfer(pup, rng.choice(buyers2), when2)

    # Pedigree pack orders
    for u in rng.sample(users, len(users) // 3):
        for _ in range(rng.randint(1, 3)):
            qty = rng.choice([1, 1, 2, 5])
            add_payment(u, _between(rng, u["createdAt"], END), "pedigree_pack", 1299 * qty, "pack x%d" % qty)

    # Sign-ins
    for u in users:
        for _ in range(rng.randint(1, 6)):
            audit.append(("owner.signed_in", _between(rng, u["createdAt"], END), u["_id"], "owner", u["_id"]))

    by_id_tmp = {x["_id"]: x for x in dogs}
    # Featured record: two parents, two transfers, a transfer payment
    featured = next(x for x in dogs if x["sireId"] and len(x["transfers"]) == 2
                    and x["transfers"][1]["to"] != x["breederId"]
                    and by_id_tmp[x["sireId"]]["ownerId"] not in (x["transfers"][0]["to"], x["transfers"][1]["to"])
                    and by_id_tmp[x["damId"]]["ownerId"] not in (x["transfers"][0]["to"], x["transfers"][1]["to"]))
    by_id = {x["_id"]: x for x in dogs}
    breeder = users_by_id[featured["breederId"]]
    sire, dam = by_id[featured["sireId"]], by_id[featured["damId"]]
    owner_now = users_by_id[featured["transfers"][1]["to"]]
    owner_before = users_by_id[featured["transfers"][0]["to"]]
    featured["name"], sire["name"], dam["name"] = "Ashgrove Wren", "Calder Ember", "Fenmoor Sloe"
    breeder["kennel"].update({"name": "Ashgrove", "affix": "Ashgrove"})
    owner_now.update({"fullName": "Imogen Hale", "email": "imogen.hale@example.test"})
    owner_before.update({"fullName": "Tobias Wray", "email": "tobias.wray@example.test"})

    # Anonymised accounts: breeders whose dogs are ancestors of other dogs.
    # Their personal details go; the pedigree links must stay.
    parents = {x["sireId"] for x in dogs} | {x["damId"] for x in dogs}
    protected = {breeder["_id"], owner_now["_id"], owner_before["_id"], sire["ownerId"], dam["ownerId"]}
    candidates = [u for u in breeders if u["_id"] not in protected
                  and any(x["breederId"] == u["_id"] and x["_id"] in parents for x in dogs)]
    for u in rng.sample(candidates, min(d["anonymised_owners"], len(candidates))):
        at = _between(rng, u["createdAt"] + timedelta(days=30), END)
        u.update({"email": None, "fullName": None, "passwordHash": None, "ssoSubject": None, "anonymisedAt": at})
        audit.append(("owner.anonymised", at, None, "owner", u["_id"]))

    audit_docs = []
    for action, at, actor, entity, entity_id in sorted(audit, key=lambda a: a[1]):
        audit_docs.append({"_id": ids.make("audit", at), "at": at, "actorId": actor, "action": action,
                           "entity": entity, "entityId": entity_id})
    meta = {"_id": "featured", "dog": featured["_id"], "sire": sire["_id"], "dam": dam["_id"],
            "owner_now": owner_now["_id"], "owner_before": owner_before["_id"], "breeder": breeder["_id"]}
    for doc in dogs:
        doc.pop("breederId")
    return {"users": users, "dogs": dogs, "litters": litters, "payments": payments, "audit_log": audit_docs}, meta


def seed(cfg):
    data, meta = build(cfg)
    db = mongo().registry
    for name in ("users", "dogs", "litters", "payments", "audit_log", "lab_meta"):
        db.drop_collection(name)
    for name, docs in data.items():
        db[name].insert_many(docs, ordered=True)
    db.lab_meta.insert_one(meta)
    return {name: len(docs) for name, docs in data.items()}
