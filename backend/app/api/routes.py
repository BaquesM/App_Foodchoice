"""REST API route handlers for accounts, recipes, ingredients, and sharing."""
import json
import logging
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

logger = logging.getLogger(__name__)

from backend.app.db.session import get_db
from backend.app.models.recipe import (
    UserAccount,
    HouseholdProfile,
    Ingredient,
    Allergen,
    Recipe,
    RecipeIngredient,
    RecipeShare,
    UserIngredientPreference,
    RecipeUpdateNotification,
    Cookbook,
    CookbookShare,
)
from backend.app.schemas.recipe import (
    AllergenOut,
    IngredientOut,
    UserAccountOut,
    HouseholdProfileCreate,
    HouseholdProfileOut,
    ProfileDietUpdate,
    ProfilePreferenceItemOut,
    PreferenceIn,
    PreferenceOut,
    RecipeCreate,
    RecipeUpdate,
    RecipeShareCreate,
    SearchRequest,
    RecipeRecommendationOut,
    RecipeNotificationOut,
    NotificationResponse,
    RecipeIngredientCreate,
    AuthSyncRequest,
    CookbookCreate,
    CookbookUpdate,
    CookbookShareCreate,
    CookbookSharedAccountOut,
    CookbookOut,
)
from backend.app.services.recommendation import search_and_rank_recipes

router = APIRouter(prefix="/api", tags=["Recipes & Accounts"])


@router.post("/auth/sync", response_model=UserAccountOut)
def sync_supabase_user(payload: AuthSyncRequest, db: Session = Depends(get_db)):
    """
    Synchronize an authenticated Supabase user with the application database.
    Links existing accounts by email if matching, or creates a new account.
    """
    clean_email = payload.email.strip().lower()
    clean_uid = payload.supabase_uid.strip()

    # 1. Match by supabase_uid or email
    account = db.query(UserAccount).filter(
        (UserAccount.supabase_uid == clean_uid) | (func.lower(UserAccount.email) == clean_email)
    ).first()

    if account:
        if not account.supabase_uid:
            account.supabase_uid = clean_uid
        if not account.email:
            account.email = clean_email
        if payload.display_name and (not account.display_name or account.display_name == account.username):
            account.display_name = payload.display_name.strip()
        db.commit()
        db.refresh(account)
        return account

    # 2. Create new account
    base_username = clean_email.split("@")[0].replace(".", "_")
    candidate_username = base_username
    counter = 1
    while db.query(UserAccount).filter_by(username=candidate_username).first():
        candidate_username = f"{base_username}_{counter}"
        counter += 1

    display_name = (
        payload.display_name.strip()
        if (payload.display_name and payload.display_name.strip())
        else candidate_username.replace("_", " ").title()
    )

    new_account = UserAccount(
        username=candidate_username,
        display_name=display_name,
        email=clean_email,
        supabase_uid=clean_uid,
    )
    db.add(new_account)
    db.flush()

    # Automatically create their own household dining profile
    default_profile = HouseholdProfile(account_id=new_account.id, name=new_account.display_name)
    db.add(default_profile)

    db.commit()
    db.refresh(new_account)
    return new_account


@router.get("/accounts", response_model=list[UserAccountOut])
def list_accounts(db: Session = Depends(get_db)):
    """Retrieve all user accounts (e.g. Curie, Einstein, Newton)."""
    return db.query(UserAccount).order_by(UserAccount.display_name).all()


@router.get("/accounts/{account_id}/profiles", response_model=list[HouseholdProfileOut])
def list_household_profiles(account_id: int, db: Session = Depends(get_db)):
    """Retrieve all household dining guest profiles for a specific account."""
    account = db.query(UserAccount).filter_by(id=account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return (
        db.query(HouseholdProfile)
        .options(selectinload(HouseholdProfile.allergen_links))
        .filter_by(account_id=account_id)
        .order_by(HouseholdProfile.name)
        .all()
    )


@router.post("/accounts/{account_id}/profiles", response_model=HouseholdProfileOut, status_code=status.HTTP_201_CREATED)
def create_household_profile(account_id: int, payload: HouseholdProfileCreate, db: Session = Depends(get_db)):
    """Create a new dining guest / household profile for an account."""
    account = db.query(UserAccount).filter_by(id=account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Profile name cannot be blank")

    existing = (
        db.query(HouseholdProfile)
        .filter_by(account_id=account_id, name=clean_name)
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail=f"Un profil nommé '{clean_name}' existe déjà pour ce foyer")

    new_profile = HouseholdProfile(account_id=account_id, name=clean_name)
    db.add(new_profile)
    db.commit()
    db.refresh(new_profile)
    return new_profile


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_200_OK)
def delete_household_profile(profile_id: int, db: Session = Depends(get_db)):
    """Delete a household dining guest profile and cascade their preferences."""
    profile = db.query(HouseholdProfile).filter_by(id=profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profil de convive introuvable.")

    profile_name = profile.name
    db.delete(profile)
    db.commit()
    return {"message": f"Convive '{profile_name}' supprimé avec succès."}


@router.put("/profiles/{profile_id}/diet", response_model=HouseholdProfileOut)
def update_profile_diet(profile_id: int, payload: ProfileDietUpdate, db: Session = Depends(get_db)):
    """Update a household profile's vegetarian/vegan flags and avoided allergens."""
    profile = db.query(HouseholdProfile).filter_by(id=profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profil de convive introuvable.")

    profile.is_vegetarian = bool(payload.is_vegetarian)
    profile.is_vegan = bool(payload.is_vegan)
    allergens = (
        db.query(Allergen).filter(Allergen.name.in_(payload.allergens)).all()
        if payload.allergens
        else []
    )
    profile.allergen_links = allergens
    db.commit()
    db.refresh(profile)
    return profile


@router.get("/profiles/{profile_id}/preferences", response_model=list[ProfilePreferenceItemOut])
def get_profile_preferences(profile_id: int, db: Session = Depends(get_db)):
    """Retrieve all ingredient preferences (-2 to +2) recorded for a profile."""
    profile = db.query(HouseholdProfile).filter_by(id=profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Household profile not found")

    prefs = (
        db.query(UserIngredientPreference)
        .join(Ingredient)
        .filter(UserIngredientPreference.profile_id == profile_id)
        .all()
    )

    return [
        ProfilePreferenceItemOut(
            ingredient_id=p.ingredient_id,
            ingredient_name=p.ingredient.name,
            category=p.ingredient.category,
            rating=p.rating,
        )
        for p in prefs
    ]


@router.get("/recipes/public", response_model=list[RecipeRecommendationOut])
def list_public_recipes(db: Session = Depends(get_db)):
    """Retrieve all public recipes in the community catalog (accessible to guests and all users)."""
    public_recipes = db.query(Recipe).filter_by(visibility="public").all()
    if not public_recipes:
        return []

    return search_and_rank_recipes(
        db=db,
        available_ingredient_ids=[],
        account_id=None,
        target_recipe_ids=[r.id for r in public_recipes],
        min_match_score=0.0,
    )


@router.get("/accounts/{account_id}/recipes", response_model=list[RecipeRecommendationOut])
def list_account_recipes(
    account_id: int,
    profile_ids: list[int] | None = Query(default=None),
    include_public: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    """Retrieve personal, directly shared, and optionally public recipes for an account."""
    account = db.query(UserAccount).filter_by(id=account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    return search_and_rank_recipes(
        db=db,
        available_ingredient_ids=[],
        account_id=account_id,
        profile_ids=profile_ids or [],
        min_match_score=0.0,
        include_public=include_public,
    )


@router.get("/ingredients", response_model=list[IngredientOut])
def list_ingredients(db: Session = Depends(get_db)):
    """Retrieve all ingredients sorted by category and name."""
    return (
        db.query(Ingredient)
        .options(
            selectinload(Ingredient.season),
            selectinload(Ingredient.diet),
            selectinload(Ingredient.allergen_links),
        )
        .order_by(Ingredient.category, Ingredient.name)
        .all()
    )


@router.get("/allergens", response_model=list[AllergenOut])
def list_allergens(db: Session = Depends(get_db)):
    """Retrieve all reference allergens sorted alphabetically by label."""
    return db.query(Allergen).order_by(Allergen.label).all()


@router.post("/recipes/search", response_model=list[RecipeRecommendationOut])
def search_recipes(payload: SearchRequest, db: Session = Depends(get_db)):
    """
    Search and rank recipes based on:
    - active account (None for anonymous guest)
    - dining household profiles (consensus & vetoes)
    - possessed ingredients
    - target servings
    - calendar month seasonality
    - minimum match score threshold
    """
    recommendations = search_and_rank_recipes(
        db=db,
        available_ingredient_ids=payload.ingredient_ids,
        target_servings=payload.target_servings,
        account_id=payload.account_id,
        profile_ids=payload.profile_ids,
        current_month=payload.month,
        min_match_score=payload.min_match_score,
        include_public=payload.include_public,
    )
    return recommendations


def _is_exact_ingredient_duplicate(db: Session, existing_recipe: Recipe, payload_ingredients: list) -> bool:
    """Check if a recipe has the exact same set of ingredients, quantities, and units."""
    existing_items = set()
    for ri in existing_recipe.recipe_ingredients:
        name = ri.ingredient.name.strip().lower() if ri.ingredient else ""
        existing_items.add((name, round(float(ri.quantity), 2), ri.unit.strip().lower()))

    payload_items = set()
    for item in payload_ingredients:
        name = ""
        if item.ingredient_id:
            ing = db.query(Ingredient).filter_by(id=item.ingredient_id).first()
            if ing:
                name = ing.name.strip().lower()
        if not name and item.name:
            name = item.name.strip().lower()
        payload_items.add((name, round(float(item.quantity), 2), (item.unit or "").strip().lower()))

    return existing_items == payload_items


def _save_recipe_ingredients(db: Session, recipe: Recipe, ingredients_payload: list, account: UserAccount):
    """Resolve and attach ingredients to a recipe."""
    for item in ingredients_payload:
        ingredient = None
        if item.ingredient_id:
            ingredient = db.query(Ingredient).filter_by(id=item.ingredient_id).first()

        if not ingredient and item.name:
            clean_name = item.name.strip()
            if clean_name:
                ingredient = db.query(Ingredient).filter(Ingredient.name.ilike(clean_name)).first()
                if not ingredient:
                    cat = item.category.strip().lower() if item.category else "autre"
                    months = (
                        item.available_months
                        if (item.available_months and len(item.available_months) > 0)
                        else list(range(1, 13))
                    )
                    is_unknown = bool(item.season_unknown)
                    ingredient = Ingredient(
                        name=clean_name.capitalize(),
                        category=cat,
                        available_months=months,
                        needs_season_review=is_unknown,
                    )
                    if item.allergens:
                        ingredient.allergen_links = (
                            db.query(Allergen).filter(Allergen.name.in_(item.allergens)).all()
                        )
                        ingredient.sync_diet()
                    db.add(ingredient)
                    db.flush()

                    if is_unknown and account:
                        logger.warning(
                            f"[ADMIN AVERTISSEMENT] Nouvel ingrédient '{ingredient.name}' (catégorie: {ingredient.category}) "
                            f"créé par le compte #{account.id} ({account.display_name}) avec 'Je sais pas' pour la saisonnalité. "
                            f"Action requise : recherche manuelle des mois de récolte/saison."
                        )
                elif item.category and ingredient.category == "autre":
                    ingredient.category = item.category.strip().lower()

        if not ingredient:
            raise HTTPException(status_code=400, detail="Chaque ingrédient doit avoir un identifiant ou un nom valide.")

        if item.category and ingredient.category == "autre":
            ingredient.category = item.category.strip().lower()

        db.add(
            RecipeIngredient(
                recipe_id=recipe.id,
                ingredient_id=ingredient.id,
                quantity=item.quantity,
                unit=item.unit,
                importance=item.importance,
            )
        )


@router.post("/recipes", response_model=RecipeRecommendationOut, status_code=status.HTTP_201_CREATED)
def create_recipe(payload: RecipeCreate, db: Session = Depends(get_db)):
    """Create a new recipe with its ingredients."""
    account = db.query(UserAccount).filter_by(id=payload.account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    clean_title = payload.title.strip()
    same_title_recipes = (
        db.query(Recipe)
        .filter(
            Recipe.account_id == payload.account_id,
            func.lower(Recipe.title) == clean_title.lower(),
        )
        .all()
    )
    for existing in same_title_recipes:
        if _is_exact_ingredient_duplicate(db, existing, payload.ingredients):
            raise HTTPException(
                status_code=400,
                detail=f"Une recette identique avec le même titre « {clean_title} » et exactement les mêmes ingrédients et quantités existe déjà dans votre compte.",
            )

    if payload.parent_recipe_id:
        parent_rec = db.query(Recipe).filter_by(id=payload.parent_recipe_id).first()
        if not parent_rec:
            raise HTTPException(status_code=400, detail="Recette originale de référence introuvable.")

    new_recipe = Recipe(
        account_id=payload.account_id,
        title=clean_title,
        instructions=payload.instructions,
        prep_time_minutes=payload.prep_time_minutes,
        cook_time_minutes=payload.cook_time_minutes,
        base_servings=payload.base_servings,
        is_freezable=payload.is_freezable,
        visibility=payload.visibility,
        parent_recipe_id=payload.parent_recipe_id,
    )
    if payload.allergens:
        new_recipe.allergen_links = db.query(Allergen).filter(Allergen.name.in_(payload.allergens)).all()
    db.add(new_recipe)
    db.flush()

    _save_recipe_ingredients(db, new_recipe, payload.ingredients, account)

    db.commit()
    db.refresh(new_recipe)

    # Return as recommendation
    single_res = search_and_rank_recipes(
        db=db,
        available_ingredient_ids=[],
        target_recipe_ids=[new_recipe.id],
        min_match_score=0.0,
    )
    matching = next((r for r in single_res if r.recipe_id == new_recipe.id), None)
    if not matching:
        raise HTTPException(status_code=500, detail="Failed to format created recipe")
    return matching


@router.put("/recipes/{recipe_id}", response_model=RecipeRecommendationOut)
def update_recipe(recipe_id: int, payload: RecipeUpdate, db: Session = Depends(get_db)):
    """Update an existing recipe owned by the active account."""
    recipe = db.query(Recipe).filter_by(id=recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recette introuvable.")

    if recipe.account_id != payload.account_id:
        raise HTTPException(status_code=403, detail="Vous ne pouvez modifier que les recettes dont vous êtes l'auteur.")

    clean_title = payload.title.strip()
    same_title_recipes = (
        db.query(Recipe)
        .filter(
            Recipe.account_id == payload.account_id,
            Recipe.id != recipe_id,
            func.lower(Recipe.title) == clean_title.lower(),
        )
        .all()
    )
    for existing in same_title_recipes:
        if _is_exact_ingredient_duplicate(db, existing, payload.ingredients):
            raise HTTPException(
                status_code=400,
                detail=f"Une autre de vos recettes porte déjà le titre « {clean_title} » avec exactement les mêmes quantités d'ingrédients.",
            )

    if payload.parent_recipe_id:
        if payload.parent_recipe_id == recipe_id:
            raise HTTPException(status_code=400, detail="Une recette ne peut pas être sa propre alternative.")
        parent_rec = db.query(Recipe).filter_by(id=payload.parent_recipe_id).first()
        if not parent_rec:
            raise HTTPException(status_code=400, detail="Recette originale de référence introuvable.")

    account = db.query(UserAccount).filter_by(id=payload.account_id).first()

    # If the recipe is currently shared with other accounts, notify them of the modification
    if recipe.shares:
        snapshot = {
            "title": recipe.title,
            "instructions": recipe.instructions,
            "prep_time_minutes": recipe.prep_time_minutes,
            "cook_time_minutes": recipe.cook_time_minutes,
            "base_servings": recipe.base_servings,
            "ingredients": [
                {
                    "name": ri.ingredient.name,
                    "category": ri.ingredient.category,
                    "quantity": ri.quantity,
                    "unit": ri.unit,
                    "importance": ri.importance,
                }
                for ri in recipe.recipe_ingredients
                if ri.ingredient
            ],
        }
        snapshot_json = json.dumps(snapshot)
        for share in recipe.shares:
            # Create a notification for each recipient account
            notif = RecipeUpdateNotification(
                recipe_id=recipe.id,
                author_id=recipe.account_id,
                recipient_account_id=share.shared_with_account_id,
                recipe_title=clean_title,
                status="pending",
                message=f"{account.display_name} a modifié la recette « {clean_title} ». Acceptez-vous cette modification ?",
                previous_snapshot=snapshot_json,
            )
            db.add(notif)

    recipe.title = clean_title
    recipe.instructions = payload.instructions
    recipe.prep_time_minutes = payload.prep_time_minutes
    recipe.cook_time_minutes = payload.cook_time_minutes
    recipe.base_servings = payload.base_servings
    recipe.is_freezable = payload.is_freezable
    recipe.visibility = payload.visibility
    recipe.parent_recipe_id = payload.parent_recipe_id
    recipe.allergen_links = (
        db.query(Allergen).filter(Allergen.name.in_(payload.allergens)).all()
        if payload.allergens
        else []
    )

    # Remove existing recipe ingredients for this recipe
    db.query(RecipeIngredient).filter_by(recipe_id=recipe.id).delete()

    _save_recipe_ingredients(db, recipe, payload.ingredients, account)

    db.commit()
    db.refresh(recipe)

    updated_recs = search_and_rank_recipes(
        db=db,
        available_ingredient_ids=[],
        account_id=recipe.account_id,
        target_recipe_ids=[recipe.id],
        min_match_score=0.0,
    )
    matching = next((r for r in updated_recs if r.recipe_id == recipe.id), None)
    if not matching:
        raise HTTPException(status_code=500, detail="Failed to format updated recipe")
    return matching


@router.get("/accounts/{account_id}/notifications", response_model=list[RecipeNotificationOut])
def get_account_notifications(account_id: int, db: Session = Depends(get_db)):
    """Retrieve pending recipe update notifications for an account."""
    notifs = (
        db.query(RecipeUpdateNotification)
        .filter_by(recipient_account_id=account_id, status="pending")
        .order_by(RecipeUpdateNotification.id.desc())
        .all()
    )
    return [
        RecipeNotificationOut(
            id=n.id,
            recipe_id=n.recipe_id,
            recipe_title=n.recipe_title,
            author_id=n.author_id,
            author_name=n.author.display_name if n.author else "Auteur",
            recipient_account_id=n.recipient_account_id,
            status=n.status,
            message=n.message,
        )
        for n in notifs
    ]


@router.post("/notifications/{notification_id}/respond")
def respond_to_notification(notification_id: int, payload: NotificationResponse, db: Session = Depends(get_db)):
    """Accept or reject an update to a shared recipe."""
    notif = db.query(RecipeUpdateNotification).filter_by(id=notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification introuvable.")

    if payload.action == "accept":
        notif.status = "accepted"
        db.commit()
        return {"status": "accepted", "message": f"Vous avez accepté la modification de la recette « {notif.recipe_title} »."}
    elif payload.action == "reject":
        notif.status = "rejected"
        # Detach shared link so recipient is no longer linked to author's updated recipe
        db.query(RecipeShare).filter_by(recipe_id=notif.recipe_id, shared_with_account_id=notif.recipient_account_id).delete()

        # Restore previous version in recipient's personal account so they keep their previous recipe version
        if notif.previous_snapshot:
            try:
                snap = json.loads(notif.previous_snapshot)
                clean_t = f"{snap.get('title', notif.recipe_title)} (version conservée)"
                kept_recipe = Recipe(
                    account_id=notif.recipient_account_id,
                    title=clean_t,
                    instructions=snap.get("instructions", ""),
                    prep_time_minutes=snap.get("prep_time_minutes", 15),
                    cook_time_minutes=snap.get("cook_time_minutes", 20),
                    base_servings=snap.get("base_servings", 4),
                    visibility="private",
                )
                db.add(kept_recipe)
                db.flush()
                recipient_acc = db.query(UserAccount).filter_by(id=notif.recipient_account_id).first()
                ing_objs = [RecipeIngredientCreate(**item) for item in snap.get("ingredients", [])]
                _save_recipe_ingredients(db, kept_recipe, ing_objs, recipient_acc)
            except Exception as e:
                logger.error(f"Failed to restore previous recipe snapshot: {e}")

        db.commit()
        return {
            "status": "rejected",
            "message": f"Modification refusée : votre version précédente de « {notif.recipe_title} » a été conservée dans votre carnet.",
        }
    else:
        raise HTTPException(status_code=400, detail="Action non reconnue (doit être 'accept' ou 'reject').")


@router.post("/recipes/{recipe_id}/visibility")
def update_recipe_visibility(recipe_id: int, visibility: str, db: Session = Depends(get_db)):
    """Option A: Toggle recipe visibility between 'private' and 'public'."""
    if visibility not in ("private", "public"):
        raise HTTPException(status_code=400, detail="Visibility must be 'private' or 'public'")

    recipe = db.query(Recipe).filter_by(id=recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    recipe.visibility = visibility
    db.commit()
    return {"recipe_id": recipe.id, "visibility": recipe.visibility}


@router.post("/recipes/{recipe_id}/share")
def share_recipe_with_account(recipe_id: int, payload: RecipeShareCreate, db: Session = Depends(get_db)):
    """Option B: Share a recipe specifically with another user account."""
    recipe = db.query(Recipe).filter_by(id=recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    target = db.query(UserAccount).filter_by(id=payload.target_account_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target account not found")

    existing = (
        db.query(RecipeShare)
        .filter_by(recipe_id=recipe_id, shared_with_account_id=payload.target_account_id)
        .first()
    )
    if not existing:
        share = RecipeShare(recipe_id=recipe_id, shared_with_account_id=payload.target_account_id)
        db.add(share)
        db.commit()

    return {"message": f"Recipe '{recipe.title}' successfully shared with {target.display_name}."}


@router.get("/recipes/shared/{share_token}", response_model=RecipeRecommendationOut)
def get_recipe_by_share_token(share_token: str, db: Session = Depends(get_db)):
    """Option C: Direct access to a recipe via unique share token (publicly accessible to anyone)."""
    recipe = db.query(Recipe).filter_by(share_token=share_token).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found or invalid share token")

    res = search_and_rank_recipes(
        db=db,
        available_ingredient_ids=[],
        target_recipe_ids=[recipe.id],
        min_match_score=0.0,
    )
    target = next((r for r in res if r.recipe_id == recipe.id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Failed to load recipe details")
    return target


@router.post("/preferences", response_model=PreferenceOut, status_code=status.HTTP_200_OK)
def set_user_preference(payload: PreferenceIn, db: Session = Depends(get_db)):
    """Record or update a household profile's rating (-2 to +2) for an ingredient."""
    profile = db.query(HouseholdProfile).filter_by(id=payload.profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Household profile not found")

    ingredient = db.query(Ingredient).filter_by(id=payload.ingredient_id).first()
    if not ingredient:
        raise HTTPException(status_code=404, detail="Ingredient not found")

    pref = (
        db.query(UserIngredientPreference)
        .filter_by(profile_id=payload.profile_id, ingredient_id=payload.ingredient_id)
        .first()
    )

    if pref:
        pref.rating = payload.rating
    else:
        pref = UserIngredientPreference(
            profile_id=payload.profile_id,
            ingredient_id=payload.ingredient_id,
            rating=payload.rating,
        )
        db.add(pref)

    db.commit()

    rating_labels = {
        2: "Adoré (+2)",
        1: "Aimé (+1)",
        0: "Neutre (0)",
        -1: "Pas aimé (-1)",
        -2: "Détesté / Veto (-2)",
    }
    label = rating_labels.get(payload.rating, f"{payload.rating}")

    return PreferenceOut(
        profile_id=payload.profile_id,
        ingredient_id=payload.ingredient_id,
        rating=payload.rating,
        message=f"Préférence pour '{ingredient.name}' par '{profile.name}' mise à jour : {label}.",
    )


@router.get("/admin/pending-season-ingredients", response_model=list[IngredientOut])
def get_pending_season_ingredients(db: Session = Depends(get_db)):
    """Retrieve all ingredients flagged as needing administrator season review."""
    return (
        db.query(Ingredient)
        .filter(Ingredient.needs_season_review == True)
        .order_by(Ingredient.name)
        .all()
    )


def _serialize_cookbook(cb: Cookbook, viewer_account_id: int) -> CookbookOut:
    """Convert a Cookbook ORM instance (with preloaded relations) into CookbookOut."""
    recipe_ids = sorted(r.id for r in cb.recipes)
    shared_with = [
        CookbookSharedAccountOut(
            account_id=s.shared_with_account.id,
            display_name=s.shared_with_account.display_name,
            username=s.shared_with_account.username,
        )
        for s in cb.shares
        if s.shared_with_account is not None
    ]
    shared_with.sort(key=lambda x: x.display_name.lower())
    shared_from_author = (
        cb.source_cookbook.author.display_name
        if cb.source_cookbook is not None and cb.source_cookbook.author is not None
        else None
    )
    return CookbookOut(
        id=cb.id,
        account_id=cb.account_id,
        author_name=cb.author.display_name if cb.author else "Inconnu",
        title=cb.title,
        description=cb.description,
        is_own=(cb.account_id == viewer_account_id),
        shared_from_author=shared_from_author,
        recipe_ids=recipe_ids,
        recipe_count=len(recipe_ids),
        shared_with=shared_with,
    )


def _cookbook_load_options():
    """Eager-loading options for Cookbook queries to avoid N+1 roundtrips."""
    return [
        selectinload(Cookbook.author),
        selectinload(Cookbook.source_cookbook).selectinload(Cookbook.author),
        selectinload(Cookbook.recipes),
        selectinload(Cookbook.shares).selectinload(CookbookShare.shared_with_account),
    ]


@router.get("/accounts/{account_id}/cookbooks", response_model=list[CookbookOut])
def list_account_cookbooks(account_id: int, db: Session = Depends(get_db)):
    """List cookbooks belonging to an account (including editable copies shared from other users)."""
    account = db.query(UserAccount).filter_by(id=account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    own_cookbooks = (
        db.query(Cookbook)
        .options(*_cookbook_load_options())
        .filter(Cookbook.account_id == account_id)
        .order_by(Cookbook.title)
        .all()
    )
    return [_serialize_cookbook(cb, account_id) for cb in own_cookbooks]


@router.post("/accounts/{account_id}/cookbooks", response_model=CookbookOut, status_code=status.HTTP_201_CREATED)
def create_cookbook(account_id: int, payload: CookbookCreate, db: Session = Depends(get_db)):
    """Create a new cookbook for an account."""
    account = db.query(UserAccount).filter_by(id=account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    clean_title = payload.title.strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="Le titre du livre ne peut pas être vide.")

    existing = (
        db.query(Cookbook)
        .filter(Cookbook.account_id == account_id, func.lower(Cookbook.title) == clean_title.lower())
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail=f"Un livre nommé « {clean_title} » existe déjà.")

    clean_desc = payload.description.strip() if payload.description else None
    cb = Cookbook(account_id=account_id, title=clean_title, description=clean_desc or None)
    db.add(cb)
    db.commit()

    loaded = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cb.id).first()
    return _serialize_cookbook(loaded, account_id)


@router.put("/cookbooks/{cookbook_id}", response_model=CookbookOut)
def update_cookbook(cookbook_id: int, payload: CookbookUpdate, db: Session = Depends(get_db)):
    """Update a cookbook's title or description (owner only)."""
    cb = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")
    if cb.account_id != payload.account_id:
        raise HTTPException(status_code=403, detail="Seul l'auteur peut modifier ce livre.")

    clean_title = payload.title.strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="Le titre du livre ne peut pas être vide.")

    duplicate = (
        db.query(Cookbook)
        .filter(
            Cookbook.account_id == payload.account_id,
            Cookbook.id != cookbook_id,
            func.lower(Cookbook.title) == clean_title.lower(),
        )
        .first()
    )
    if duplicate:
        raise HTTPException(status_code=400, detail=f"Un autre livre porte déjà le nom « {clean_title} ».")

    cb.title = clean_title
    cb.description = payload.description.strip() if payload.description else None
    db.commit()
    db.refresh(cb)
    return _serialize_cookbook(cb, payload.account_id)


@router.delete("/cookbooks/{cookbook_id}", status_code=status.HTTP_200_OK)
def delete_cookbook(cookbook_id: int, account_id: int = Query(...), db: Session = Depends(get_db)):
    """Delete a cookbook without deleting its recipes (owner only)."""
    cb = db.query(Cookbook).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")
    if cb.account_id != account_id:
        raise HTTPException(status_code=403, detail="Seul l'auteur peut supprimer ce livre.")

    title = cb.title
    db.delete(cb)
    db.commit()
    return {"message": f"Livre « {title} » supprimé."}


@router.get("/cookbooks/{cookbook_id}/recipes", response_model=list[RecipeRecommendationOut])
def list_cookbook_recipes(cookbook_id: int, account_id: int = Query(...), db: Session = Depends(get_db)):
    """List full recipe details contained in a cookbook (for owner or shared recipients)."""
    cb = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")

    is_shared_recipient = any(s.shared_with_account_id == account_id for s in cb.shares)
    if cb.account_id != account_id and not is_shared_recipient:
        raise HTTPException(status_code=403, detail="Vous n'avez pas accès à ce livre.")

    recipe_ids = [r.id for r in cb.recipes]
    if not recipe_ids:
        return []

    return search_and_rank_recipes(
        db=db,
        available_ingredient_ids=[],
        account_id=account_id,
        target_recipe_ids=recipe_ids,
        min_match_score=0.0,
    )


@router.post("/cookbooks/{cookbook_id}/recipes/{recipe_id}", response_model=CookbookOut)
def add_recipe_to_cookbook(
    cookbook_id: int,
    recipe_id: int,
    account_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Attach an existing recipe to a cookbook (owner only)."""
    cb = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")
    if cb.account_id != account_id:
        raise HTTPException(status_code=403, detail="Seul l'auteur peut modifier ce livre.")

    recipe = db.query(Recipe).filter_by(id=recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recette introuvable.")

    if all(r.id != recipe_id for r in cb.recipes):
        cb.recipes.append(recipe)

        # Propagate newly added recipe to linked copies owned by active share recipients
        active_recipient_ids = {s.shared_with_account_id for s in cb.shares}
        if active_recipient_ids:
            linked_copies = (
                db.query(Cookbook)
                .options(selectinload(Cookbook.recipes))
                .filter(
                    Cookbook.source_cookbook_id == cb.id,
                    Cookbook.account_id.in_(active_recipient_ids),
                )
                .all()
            )
            for copy_cb in linked_copies:
                if all(r.id != recipe_id for r in copy_cb.recipes):
                    copy_cb.recipes.append(recipe)

        db.commit()
        db.refresh(cb)

    return _serialize_cookbook(cb, account_id)


@router.delete("/cookbooks/{cookbook_id}/recipes/{recipe_id}", response_model=CookbookOut)
def remove_recipe_from_cookbook(
    cookbook_id: int,
    recipe_id: int,
    account_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Detach a recipe from a cookbook without deleting the recipe (owner only)."""
    cb = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")
    if cb.account_id != account_id:
        raise HTTPException(status_code=403, detail="Seul l'auteur peut modifier ce livre.")

    cb.recipes = [r for r in cb.recipes if r.id != recipe_id]
    db.commit()
    db.refresh(cb)
    return _serialize_cookbook(cb, account_id)


@router.post("/cookbooks/{cookbook_id}/share", response_model=CookbookOut)
def share_cookbook(cookbook_id: int, payload: CookbookShareCreate, db: Session = Depends(get_db)):
    """Share a cookbook with another user account (owner only)."""
    cb = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")
    if cb.account_id != payload.account_id:
        raise HTTPException(status_code=403, detail="Seul l'auteur peut partager ce livre.")
    if payload.target_account_id == cb.account_id:
        raise HTTPException(status_code=400, detail="Vous ne pouvez pas partager un livre avec vous-même.")

    target = db.query(UserAccount).filter_by(id=payload.target_account_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Compte destinataire introuvable.")

    already = any(s.shared_with_account_id == target.id for s in cb.shares)
    if not already:
        db.add(CookbookShare(cookbook_id=cb.id, shared_with_account_id=target.id))

        # Create (or re-link) an independent editable copy for the recipient
        existing_copy = (
            db.query(Cookbook)
            .options(selectinload(Cookbook.recipes))
            .filter(Cookbook.account_id == target.id, Cookbook.source_cookbook_id == cb.id)
            .first()
        )
        if not existing_copy:
            copy_title = cb.title
            title_conflict = (
                db.query(Cookbook)
                .filter(Cookbook.account_id == target.id, func.lower(Cookbook.title) == copy_title.lower())
                .first()
            )
            if title_conflict:
                author_label = cb.author.display_name if cb.author else "partagé"
                copy_title = f"{cb.title} ({author_label})"
                suffix = 2
                while (
                    db.query(Cookbook)
                    .filter(Cookbook.account_id == target.id, func.lower(Cookbook.title) == copy_title.lower())
                    .first()
                ):
                    copy_title = f"{cb.title} ({author_label} {suffix})"
                    suffix += 1

            new_copy = Cookbook(
                account_id=target.id,
                title=copy_title,
                description=cb.description,
                source_cookbook_id=cb.id,
                recipes=list(cb.recipes),
            )
            db.add(new_copy)
        else:
            existing_ids = {r.id for r in existing_copy.recipes}
            for r in cb.recipes:
                if r.id not in existing_ids:
                    existing_copy.recipes.append(r)

        db.commit()

    reloaded = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cb.id).first()
    return _serialize_cookbook(reloaded, payload.account_id)


@router.delete("/cookbooks/{cookbook_id}/share/{target_account_id}", response_model=CookbookOut)
def unshare_cookbook(
    cookbook_id: int,
    target_account_id: int,
    account_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Revoke a cookbook share and stop syncing future recipes to the recipient's copy."""
    cb = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cookbook_id).first()
    if not cb:
        raise HTTPException(status_code=404, detail="Livre introuvable.")
    if cb.account_id != account_id:
        raise HTTPException(status_code=403, detail="Seul l'auteur peut gérer les partages de ce livre.")

    share = (
        db.query(CookbookShare)
        .filter_by(cookbook_id=cookbook_id, shared_with_account_id=target_account_id)
        .first()
    )
    if share:
        db.delete(share)

    linked_copy = (
        db.query(Cookbook)
        .filter(Cookbook.account_id == target_account_id, Cookbook.source_cookbook_id == cookbook_id)
        .first()
    )
    if linked_copy:
        linked_copy.source_cookbook_id = None

    db.commit()

    reloaded = db.query(Cookbook).options(*_cookbook_load_options()).filter_by(id=cb.id).first()
    return _serialize_cookbook(reloaded, account_id)
