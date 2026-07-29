"""Seede une boutique avec des produits de test, pour vérifier la pagination
(l'API plafonne page_size à 100 — voir app/routers/products.py).

Usage :
    python scripts/seed_products.py --shop-id 2 --count 250
    python scripts/seed_products.py --shop-id 2 --count 250 --dry-run
    python scripts/seed_products.py --shop-id 2 --delete-seed   # nettoyage

Idempotent : les produits déjà présents (même nom, même boutique) ne sont pas
recréés, donc on peut relancer la commande avec un --count plus grand pour
compléter. Les produits créés par ce script portent une référence "SEED-xxx",
ce qui permet de les supprimer proprement avec --delete-seed sans toucher aux
vrais produits de la boutique.
"""

import argparse
import random
import sys
import unicodedata
from itertools import cycle
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import SessionLocal  # noqa: E402
from app.models.models import Category, Product, Shop  # noqa: E402

# Catalogue de base couvrant tout l'alphabet (le bug original faisait
# disparaître les produits commençant par les dernières lettres, ex. "Z").
BASE_CATALOG = [
    ("Ananas", "kg"), ("Avocat", "kg"), ("Ail", "kg"), ("Arachide grillée", "kg"),
    ("Beignets", "unite"), ("Beurre de karité", "unite"), ("Biscuits", "unite"),
    ("Café Touba", "unite"), ("Carotte", "kg"), ("Chocolat en poudre", "unite"),
    ("Dattes", "kg"), ("Détergent", "unite"), ("Dentifrice", "unite"),
    ("Eau minérale 1.5L", "unite"), ("Épices mélangées", "unite"), ("Éponge", "unite"),
    ("Farine de blé", "kg"), ("Fromage", "unite"), ("Fruit de la passion", "kg"),
    ("Gombo", "kg"), ("Gingembre", "kg"), ("Gel douche", "unite"),
    ("Huile d'arachide", "L"), ("Haricot", "kg"), ("Harissa", "unite"),
    ("Igname", "kg"), ("Insecticide", "unite"),
    ("Jus de bissap", "unite"), ("Jus de gingembre", "unite"), ("Jus de bouye", "unite"),
    ("Ketchup", "unite"), ("Kinkeliba", "unite"),
    ("Lait en poudre", "unite"), ("Lentilles", "kg"), ("Lessive en poudre", "unite"),
    ("Mangue", "kg"), ("Maïs", "kg"), ("Mayonnaise", "unite"),
    ("Nescafé", "unite"), ("Noix de coco", "unite"), ("Nouilles instantanées", "unite"),
    ("Oignon", "kg"), ("Œufs", "unite"), ("Olives", "unite"),
    ("Pain de sucre", "unite"), ("Pâtes alimentaires", "unite"), ("Piment", "kg"),
    ("Quinoa", "kg"),
    ("Riz brisé", "kg"), ("Riz parfumé", "kg"), ("Rasoir", "unite"),
    ("Savon de Marseille", "unite"), ("Sac de sucre", "kg"), ("Sel fin", "kg"),
    ("Thé Lipton", "unite"), ("Tomate fraîche", "kg"), ("Tomate en boîte", "unite"),
    ("Umeboxi (prune salée)", "unite"),
    ("Vinaigre", "unite"), ("Vermicelle", "unite"),
    ("Wax imprimé", "unite"),
    ("Xylitol (édulcorant)", "unite"),
    ("Yaourt nature", "unite"), ("Yassa mix (épices)", "unite"),
    ("Zeste de citron", "unite"), ("Zébu séché (viande)", "kg"),
]

# Descripteurs utilisés pour dériver plusieurs produits uniques à partir d'un
# même article de base (formats/conditionnements), afin d'atteindre le volume
# demandé sans se répéter.
VARIANTS = [
    "250g", "500g", "1kg", "2kg", "5kg", "10kg", "25kg",
    "Petit format", "Format familial", "Pack x6", "Pack x12", "Import", "Local",
]

DEFAULT_CATEGORY_NAMES = ["Épicerie", "Boissons", "Hygiène", "Fruits & Légumes", "Autres"]

SEED_REFERENCE_PREFIX = "SEED-"


def sort_key(name: str) -> str:
    """Clé de tri qui ignore les accents (Éponge doit se ranger avec les 'E',
    pas après 'Z') — uniquement pour l'aperçu console, la vraie DB collationne
    correctement."""
    return unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()


def build_candidate_names(count: int) -> list[str]:
    """Génère des noms de produits uniques, réalistes, en couvrant tout l'alphabet."""
    names: list[str] = [name for name, _unit in BASE_CATALOG]
    variant_cycle = cycle(VARIANTS)
    idx = 0
    while len(names) < count + len(BASE_CATALOG):
        base_name, _unit = BASE_CATALOG[idx % len(BASE_CATALOG)]
        variant = next(variant_cycle)
        names.append(f"{base_name} {variant}")
        idx += 1
    # Dédoublonne en conservant l'ordre.
    seen: set[str] = set()
    unique_names: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            unique_names.append(n)
    return unique_names


def unit_for_name(name: str) -> str:
    base = name.split(" ")[0]
    for base_name, unit in BASE_CATALOG:
        if base_name.split(" ")[0] == base:
            return unit
    return "unite"


def ensure_categories(db, shop_id: int) -> list[Category]:
    existing = db.query(Category).filter(Category.shop_id == shop_id).all()
    by_name = {c.name: c for c in existing}
    categories = list(existing)
    for name in DEFAULT_CATEGORY_NAMES:
        if name not in by_name:
            cat = Category(shop_id=shop_id, name=name)
            db.add(cat)
            categories.append(cat)
            by_name[name] = cat
    if categories:
        db.flush()  # attribue les IDs sans committer
    return categories


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--shop-id", type=int, required=True, help="ID de la boutique à seeder")
    parser.add_argument("--count", type=int, default=250, help="Nombre total de produits de test visé (défaut: 250)")
    parser.add_argument("--dry-run", action="store_true", help="N'insère rien, affiche seulement ce qui serait fait")
    parser.add_argument("--delete-seed", action="store_true", help="Supprime les produits créés par ce script (référence SEED-*) pour cette boutique")
    parser.add_argument("--seed", type=int, default=42, help="Graine aléatoire pour des données reproductibles")
    args = parser.parse_args()

    random.seed(args.seed)
    db = SessionLocal()
    try:
        shop = db.query(Shop).filter(Shop.id == args.shop_id).first()
        if not shop:
            print(f"Boutique {args.shop_id} introuvable.")
            sys.exit(1)

        if args.delete_seed:
            to_delete = (
                db.query(Product)
                .filter(Product.shop_id == args.shop_id, Product.reference.like(f"{SEED_REFERENCE_PREFIX}%"))
                .all()
            )
            print(f"{len(to_delete)} produit(s) de seed à supprimer pour '{shop.name}' (id={shop.id}).")
            if not args.dry_run:
                for p in to_delete:
                    db.delete(p)
                db.commit()
                print("Supprimé.")
            return

        existing_names = {
            n for (n,) in db.query(Product.name).filter(Product.shop_id == args.shop_id).all()
        }

        candidates = build_candidate_names(args.count)
        to_create = [n for n in candidates if n not in existing_names][: max(args.count - len(existing_names), 0)]

        if not to_create:
            print(
                f"'{shop.name}' (id={shop.id}) a déjà {len(existing_names)} produit(s) "
                f">= la cible de {args.count}. Rien à faire."
            )
            return

        categories = ensure_categories(db, args.shop_id)
        cat_cycle = cycle(categories)

        print(f"Boutique : {shop.name} (id={shop.id})")
        print(f"Produits existants : {len(existing_names)}")
        print(f"Produits à créer   : {len(to_create)}")
        print(f"Catégories utilisées : {[c.name for c in categories]}")

        if args.dry_run:
            print("\n--dry-run : aperçu des 10 premiers et 10 derniers noms (tri alphabétique) :")
            preview = sorted(to_create, key=sort_key)
            for n in preview[:10]:
                print(f"  A→ {n}")
            for n in preview[-10:]:
                print(f"  Z→ {n}")
            return

        for i, name in enumerate(to_create):
            category = next(cat_cycle)
            unit = unit_for_name(name)
            pack_size = random.choice([1, 1, 1, 6, 12, 24])  # ~50% avec conditionnement carton
            product = Product(
                shop_id=args.shop_id,
                category_id=category.id,
                name=name,
                reference=f"{SEED_REFERENCE_PREFIX}{i + 1:04d}",
                unit_price=float(random.randint(50, 25000) // 25 * 25),
                quantity=float(random.randint(0, 300)),
                unit=unit,
                pack_size=pack_size,
            )
            db.add(product)

        db.commit()
        total_now = db.query(Product).filter(Product.shop_id == args.shop_id).count()
        print(f"\n{len(to_create)} produit(s) créé(s). Total désormais pour la boutique : {total_now}.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
