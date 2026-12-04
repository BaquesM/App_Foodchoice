# Guide du Projet FoodChoice (CLAUDE.md)

Ce document sert de mémoire technique pour le projet **FoodChoice**.

---

## 1. Préférences de travail
Le profil de Marion et les règles de travail (pas à pas, validation avant action, exemples concrets, langues, Git) sont dans `~/.claude/CLAUDE.md`. Ce fichier ne décrit que le projet **FoodChoice**.

---

## 2. Stack Technique Retenue
* **Langage Backend :** Python 3.10+
* **Framework API :** FastAPI + Pydantic (validation des schémas de données)
* **Serveur ASGI :** Uvicorn
* **Base de données & ORM :** PostgreSQL (Supabase, prod) / SQLite (développement local) via SQLAlchemy (avec chargement eager `selectinload` pour éviter les requêtes N+1 entre Render et Supabase)
* **Authentification :** Supabase Auth (inscription/connexion email, `Site URL` + `emailRedirectTo`) synchronisée avec `user_accounts`
* **Migrations :** Alembic (`backend/alembic.ini`, `backend/migrations/versions/`, head actuel : `0008`), appliquées automatiquement au démarrage du serveur par `init_db()` (donc à chaque déploiement Render)
* **Frontend :** HTML5 sémantique, CSS Natif (variables CSS, Flexbox/Grid, responsive), JavaScript moderne (ES6+, `fetch` asynchrone)
* **DevOps & Déploiement :** Git/GitHub, Docker, hébergement Cloud (Render : `https://app-foodchoice.onrender.com`) accessible sur mobile et PC
* **Tests :** pytest, httpx (35 tests sur base SQLite temporaire isolée, construite via les migrations : voir `backend/tests/conftest.py`)

---

## 3. Objectifs Fonctionnels de FoodChoice
1. **Gestion des ingrédients :** Saisie des ingrédients disponibles dans le frigo/placard et calendrier de saisonnalité.
2. **Moteur de recettes :** Correspondance intelligente (score de matching selon les ingrédients possédés) et filtres avancés (mes recettes, sans gluten, sans lactose, végétarien, végan, exclusion d'allergènes, 100 % de saison, slider de temps total max).
3. **Saisonnalité, régimes & allergènes :** Chaque ingrédient a ses mois de disponibilité, ses régimes (`is_vegetarian`, `is_vegan`) et ses allergènes (14 allergènes officiels UE).
4. **Apprentissage des goûts & régimes des convives :** Prise en compte des ingrédients aimés/rejetés (-2 à +2) ainsi que des régimes (végétarien/végan) et allergènes évités de chaque convive pour pondérer les recommandations et signaler automatiquement les vétos.

> [!NOTE]
> Le moteur de substitution a été **abandonné** (table `substitutions` supprimée par la migration `0003`). Un ingrédient est `available` ou `missing`. Un veto (note -2, régime ou allergène incompatible) d'un convive sélectionné n'exclut pas la recette : il affiche une bannière d'alerte et la fait passer après les recettes sans veto.

---

## 4. Modèle de Données (migrations `0001` → `0008`)
```
ingredients (id, name, category, needs_season_review)
   1..1  ingredient_seasons (ingredient_id PK/FK, jan … dec : 12 booléens)
   1..1  ingredient_diets (ingredient_id PK/FK, is_vegetarian, is_vegan)
   0..n  ingredient_allergens (ingredient_id, allergen_id)  ->  allergens (id, name, label)

recipes (id, account_id, title, instructions, prep_time_minutes, cook_time_minutes,
         base_servings, is_freezable, visibility, share_token, parent_recipe_id)
   0..n  recipe_ingredients (recipe_id, ingredient_id, quantity, unit, importance)
   0..n  recipe_allergens (recipe_id, allergen_id)  ->  allergens

household_profiles (id, account_id, name, is_vegetarian, is_vegan)
   0..n  user_ingredient_preferences (profile_id, ingredient_id, rating)
   0..n  profile_allergens (profile_id, allergen_id)  ->  allergens
```
* L'API expose `available_months: [6, 7, 8]`, `allergens: ["lait"]`, `is_vegetarian` et `is_vegan` (via les propriétés du modèle `Ingredient` et l'inférence automatique `infer_diets()` / `sync_diet()`).
* `ingredient_seasons`, `ingredient_diets` et `ingredient_allergens` se vident automatiquement quand on supprime un ingrédient (`ON DELETE CASCADE`). `recipe_ingredients` et `user_ingredient_preferences` **bloquent** la suppression tant qu'elles le référencent.
* **Performance :** toute nouvelle relation SQLAlchemy lue sur `/api/ingredients`, `/api/accounts/.../profiles` ou `search_and_rank_recipes()` doit être chargée via `selectinload`.
* Les ids ne sont jamais recalculés : les trous de numérotation sont normaux.
* Le seed de `init_db.py` crée 3 comptes de test (`curie`, `einstein`, `newton`) uniquement si aucun compte n'existe (jamais sur Supabase).

---

## 5. Feuille de Route (Roadmap & Backlog)
* **Réalisé :**
  * Profils du foyer, notation des goûts (-2 à +2), régimes (végétarien/végan) et allergènes évités par convive avec vétos automatiques dans **Trouver une recette** et **Mes Recettes**.
  * Dockerisation, déploiement Render + Supabase PostgreSQL + Supabase Auth, migrations Alembic (`0001`–`0008`), optimisation N+1 (`selectinload`).
  * Saisonnalité en booléens, régimes ingrédients (`ingredient_diets`), 14 allergènes UE (icônes + tooltips), script `scripts/add_ingredient.py`.
  * Barre de filtres complète (mes recettes, sans gluten, sans lactose, végétarien, végan, allergènes, 100 % de saison, slider temps max personnalisable 5–90 min / illimité).
  * Création/édition de recettes : option `❄️ Congélable`, ajout d'ingrédients inconnus avec saison + allergènes, réorganisation d'étapes par glisser-déposer (sur la pastille numéro) et touche Entrée, liens de partage publics (`?share=<token>`).
* **Idées / Prochaines étapes :**
  * Recherche par titre dans **Mes Recettes**.
  * Filtre `❄️ Congélable` dans la barre de filtres.
  * Bouton « Copier la liste de courses » (ingrédients manquants ajustés aux portions).
  * Type de plat (Entrée, Plat, Dessert, Apéro…) avec filtre dédié.
  * Favoris (épingler ses recettes préférées, y compris publiques).
  * Vue détaillée « Mode Cuisine » (pas à pas avec minuteurs et ingrédients barrables).

---

## 6. Commandes Utiles (Cheatsheet)
```bash
# Activer l'environnement virtuel
source .venv/bin/activate

# Lancer le serveur en mode développement (rechargement automatique)
uvicorn backend.app.main:app --reload --port 8080

# Lancer la suite de tests
pytest backend/tests

# Ajouter un ingrédient (catégorie, mois, allergènes) en local ou sur Supabase
python scripts/add_ingredient.py

# Migrations (depuis la racine du projet)
alembic -c backend/alembic.ini upgrade head                              # appliquer
alembic -c backend/alembic.ini revision --autogenerate -m "description"  # générer (à relire !)
```
Pour viser Supabase avec le script, mettre `SUPABASE_DATABASE_URL` dans `.env` (ignoré par git, voir `.env.example`).
