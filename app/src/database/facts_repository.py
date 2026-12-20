"""
MongoDB repository for the Daily Facts feature.

Handles deduplication, storage, and retrieval of generated facts.
"""

import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import List, Optional

from pymongo.errors import DuplicateKeyError

from configs.config import get_config
from src.database.connection import get_db
from src.facts.country_media_plan import ENRICHMENT_VERSION

logger = logging.getLogger(__name__)

cfg = get_config()


def _compute_content_hash(headline_fact: str) -> str:
    """Compute a SHA-256 hash of the headline for exact deduplication."""
    return hashlib.sha256(headline_fact.strip().lower().encode("utf-8")).hexdigest()


def _extract_topic_key(topic: str) -> str:
    """
    Extract a compact 2-word key from a topic string.

    Examples:
        'Indian Spice Production' -> 'Spice Production'
        'Chandrayaan Moon Mission' -> 'Moon Mission'
        'UPI' -> 'UPI'
    """
    return topic.strip()


def get_recent_topic_keys(category: str, limit: Optional[int] = None) -> List[str]:
    """
    Fetch recent short topic keys for a specific category.

    Used as a compact deduplication blocklist in the LLM prompt.
    Only returns topic_key values for the requested category.
    """
    if limit is None:
        limit = cfg.FACTS_DEDUP_LIMIT

    db = get_db()
    cursor = (
        db[cfg.DAILY_FACTS_COLLECTION]
        .find(
            {"category": category},
            {"topic_key": 1, "_id": 0},
        )
        .sort("created_at", -1)
        .limit(limit)
    )
    return [doc["topic_key"] for doc in cursor if "topic_key" in doc]


def country_index():
    collection = get_db()[cfg.DAILY_FACTS_COLLECTION]
    pipeline = [
        {'$match': {'category': 'country', 'full_response.country_profile.identity.iso2': {'$type': 'string'}}},
        {'$sort': {'created_at': -1}},
        {'$group': {'_id': '$full_response.country_profile.identity.iso2', 'topic': {'$first': '$topic'},
                    'created_at': {'$first': '$created_at'}, 'version': {'$first': '$full_response.country_profile.guide.version'}}},
    ]
    return {row['_id']: {'topic': row['topic'], 'generated_at': row['created_at'].isoformat(),
                         'version': row.get('version')} for row in collection.aggregate(pipeline)}


def country_profile(code):
    return get_db()[cfg.DAILY_FACTS_COLLECTION].find_one(
        {'category': 'country', 'full_response.country_profile.identity.iso2': code,
         'full_response.country_profile.guide.version': {'$in': [1, 2]}}, {'_id': 0}, sort=[('created_at', -1)])


def store_fact(fact_response: dict, category: str, generation_metadata: Optional[dict] = None) -> Optional[str]:
    """
    Store a generated fact in MongoDB for deduplication and caching.

    Returns the content_hash on success, None if a duplicate was detected.
    """
    headline = fact_response.get("headline_fact", "")
    topic = fact_response.get("topic", "")
    profile = fact_response.get('country_profile') or {}
    if category == 'country' and profile.get('guide', {}).get('version') in (1, 2):
        # The existing unique content_hash index serializes competing inserts.
        headline = 'country/guide/1/' + profile['identity']['iso2']
    content_hash = _compute_content_hash(headline)

    document = {
        "category": category,
        "topic": topic,
        "topic_key": _extract_topic_key(topic),
        "headline_fact": headline,
        "full_response": fact_response,
        "content_hash": content_hash,
        "created_at": datetime.now(timezone.utc),
        "generation_metadata": generation_metadata or {},
    }

    db = get_db()
    try:
        db[cfg.DAILY_FACTS_COLLECTION].insert_one(document)
        logger.info(
            "Stored fact for category '%s': %s", category, topic
        )
        return content_hash
    except DuplicateKeyError:
        logger.info(
            "Duplicate fact detected (hash=%s), skipping storage",
            content_hash[:12],
        )
        return None


def get_random_cached_fact(category: str, include_metadata: bool = False) -> Optional[dict]:
    """
    Retrieve a beginner/intermediate fact for emergency fallback.

    Uses MongoDB's $sample aggregation to pick a random document.
    """
    db = get_db()
    pipeline = [
        {"$match": {"category": category, "full_response.difficulty_level": {
            "$in": ["beginner", "intermediate", "Beginner", "Intermediate"]}}},
        {"$sample": {"size": 1}},
        {"$project": {"full_response": 1, "content_hash": 1, "images": 1, "image_status": 1, "image_started_at": 1, "generation_metadata": 1,"image_credits":1,"photo_selection":1, "_id": 0}},
    ]
    results = list(db[cfg.DAILY_FACTS_COLLECTION].aggregate(pipeline))
    if results:
        return results[0] if include_metadata else results[0].get("full_response")
    return None


def get_facts_list(
    category: Optional[str] = None, limit: int = 20, skip: int = 0, search: Optional[str] = None
) -> List[dict]:
    """
    Retrieve a paginated list of previously generated facts.
    Optionally filter by category.
    """
    db = get_db()
    query = {}
    if category:
        query["category"] = category
    if search and search.strip():
        pattern = re.escape(search.strip())
        query["$or"] = [
            {f"full_response.{field}": {"$regex": pattern, "$options": "i"}}
            for field in ("topic", "headline_fact", "tags", "learning.main_idea")
        ]

    cursor = (
        db[cfg.DAILY_FACTS_COLLECTION]
        .find(query, {"_id": 0})
        .sort("created_at", -1)
        .skip(skip)
        .limit(limit)
    )
    
    # We want to return the full fact responses, but maybe with a timestamp.
    # The stored document has "full_response" inside it, let's extract it.
    results = []
    for doc in cursor:
        fact_data = doc.get("full_response", {})
        # Optionally attach the generation timestamp
        if "created_at" in doc:
            fact_data["generated_at"] = doc["created_at"].isoformat()
        
        # Attach the content_hash so the frontend can reference it (e.g., for deletion)
        if "content_hash" in doc:
            fact_data["content_hash"] = doc["content_hash"]
            
        # Attach the OCI PAR image URLs
        if "images" in doc:
            fact_data["images"] = doc["images"]
        if 'image_credits' in doc:
            fact_data['image_credits'] = doc['image_credits']
        if 'country_photo_galleries' in doc:
            fact_data['country_photo_galleries'] = doc['country_photo_galleries']
        if 'photo_selection' in doc:fact_data['photo_selection']=doc['photo_selection']
        from src.facts.lifecycle import image_generation_state
        fact_data['image_generation']=image_generation_state(doc,cfg.FACT_IMAGE_TIMEOUT_SECONDS)
            
        results.append(fact_data)
        
    return results


def update_fact_images(content_hash: str, images: dict) -> bool:
    """
    Update a fact with its generated image URLs (cover, history, how_it_works).
    """
    db = get_db()
    result = db[cfg.DAILY_FACTS_COLLECTION].update_one(
        {"content_hash": content_hash},
        {"$set": {"images": images, "image_ready": True}}
    )
    return result.modified_count > 0


def delete_fact(content_hash: str) -> bool:
    """
    Delete a fact by its content_hash.
    """
    db = get_db()
    result = db[cfg.DAILY_FACTS_COLLECTION].delete_one({"content_hash": content_hash})
    return result.deleted_count > 0


def get_fact_by_hash(content_hash: str) -> Optional[dict]:
    """
    Fetch a fact by its content hash.
    """
    db = get_db()
    return db[cfg.DAILY_FACTS_COLLECTION].find_one({"content_hash": content_hash}, {"_id": 0})


def start_fact_images(content_hash: str, keys: list) -> None:
    """Persist image work before scheduling it, including retry attempts."""
    updates = {f"image_status.{key}": "processing" for key in keys}
    updates.update(image_started_at=datetime.now(timezone.utc), image_ready=False)
    get_db()[cfg.DAILY_FACTS_COLLECTION].update_one(
        {"content_hash": content_hash}, {"$set": updates})


def set_fact_image_state(content_hash: str, key: str, status: str, url=None, credit=None, gallery=None, clear=False) -> None:
    """Save each result separately so partial results are immediately visible."""
    updates = {f"image_status.{key}": status}
    if url:
        updates[f"images.{key}"] = url
    if credit:
        updates[f"image_credits.{key}"] = credit
    if gallery is not None:
        updates[f'country_photo_galleries.{key}'] = gallery
    change={"$set":updates}
    if clear:
        change['$unset']={f'images.{key}':'',f'image_credits.{key}':''}
    get_db()[cfg.DAILY_FACTS_COLLECTION].update_one(
        {"content_hash": content_hash}, change)


def save_agriculture_photo_plan(content_hash: str, fact: dict, previous_photos=None) -> bool:
    """Compare-and-set a repaired/expanded plan; preserve every ready asset."""
    path='full_response.agriculture_lesson.photos'
    query={'content_hash':content_hash,'full_response.article_type':'agriculture_lesson'}
    if previous_photos is None:query['$or']=[{path:[]},{path:None}]
    else:query[path]=previous_photos
    updates={path:fact['agriculture_lesson']['photos'],'full_response.agriculture_media':fact['agriculture_media']}
    if fact.get('visual_suggestions',{}).get('how_it_works'):
        updates['full_response.visual_suggestions']=fact['visual_suggestions']
        updates['full_response.image_details']=fact['image_details']
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one(query,{'$set':updates})
    return result.matched_count==1


def save_nature_photo_plan(content_hash: str, fact: dict) -> bool:
    """Persist only a missing legacy Nature plan; preserve text and ready assets."""
    path='full_response.nature_lesson.photos'
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({
        'content_hash':content_hash,'full_response.article_type':'nature_lesson',
        '$or':[{path:[]},{path:None}]}, {'$set':{
            path:fact['nature_lesson']['photos'],
            'full_response.nature_media.photo_plan_version':1,
            'full_response.nature_media.photo_plan_source':'fallback'}})
    return result.matched_count == 1


def save_drinks_photo_plan(content_hash: str, fact: dict) -> bool:
    path='full_response.drinks_lesson.photos'
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({'content_hash':content_hash,
        'full_response.article_type':'drinks_lesson','$or':[{path:[]},{path:None}]}, {'$set':{
        path:fact['drinks_lesson']['photos'],'full_response.drinks_media.photo_plan_version':fact.get('drinks_media',{}).get('photo_plan_version',1),
        'full_response.drinks_media.photo_plan_source':'fallback'}})
    return result.matched_count==1


def set_fact_photo_selection(content_hash: str,state:dict) -> None:
    """Persist progress only, never a cached LLM ranking response."""
    get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({'content_hash':content_hash},{'$set':{'photo_selection':state}})

def claim_country_photo_enrichment(content_hash: str) -> bool:
    """One cached photo-only search per plan version, with recovery after a stale worker."""
    from datetime import timedelta
    now=datetime.now(timezone.utc)
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({'content_hash':content_hash,'$or':[
        {'country_photo_enrichment.version':{'$ne':ENRICHMENT_VERSION},
         'country_photo_enrichment.status':{'$ne':'processing'}},
        {'country_photo_enrichment.status':{'$in':['processing','failed']},'country_photo_enrichment.started_at':{'$lt':now-timedelta(minutes=15)}}]},
        {'$set':{'country_photo_enrichment':{'version':ENRICHMENT_VERSION,'status':'processing','started_at':now},
            'full_response.country_media.photo_ranking_version':1,'full_response.country_media.photo_timeout_seconds':720,
            'full_response.country_media.version':2,'full_response.country_media.photo_layout':'contextual_v2'}})
    return result.modified_count==1

def finish_country_photo_enrichment(content_hash: str,status='completed') -> None:
    get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({'content_hash':content_hash},{'$set':{
        'country_photo_enrichment.version':ENRICHMENT_VERSION,'country_photo_enrichment.status':status,
        'country_photo_enrichment.finished_at':datetime.now(timezone.utc)}})

def finish_fact_images(content_hash: str) -> None:
    """Update the legacy completion flag without overwriting concurrent results."""
    from src.facts.lifecycle import image_generation_state
    document = get_fact_by_hash(content_hash)
    if document:
        state = image_generation_state(document, cfg.FACT_IMAGE_TIMEOUT_SECONDS)
        get_db()[cfg.DAILY_FACTS_COLLECTION].update_one(
            {"content_hash": content_hash},
            {"$set": {"image_ready": state["status"] == "completed"}},
        )


def save_culture_photo_plan(content_hash: str, fact: dict, previous_photos=None) -> bool:
    """Replace the exact plan read by this worker; do not overwrite concurrent repairs."""
    path='full_response.culture_lesson.photos'
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({
        'content_hash':content_hash,'full_response.article_type':'culture_lesson',path:previous_photos},
        {'$set':{path:fact['culture_lesson']['photos'],
                 'full_response.culture_media.photo_plan_version':1,
                 'full_response.culture_media.photo_plan_source':fact.get('culture_media',{}).get('photo_plan_source','fallback')}})
    return result.matched_count==1


def save_history_photo_plan(content_hash: str, fact: dict, previous_photos=None) -> bool:
    """Compare-and-swap the exact photo plan, preserving article text and ready images."""
    path='full_response.history_lesson.photos'
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({
        'content_hash':content_hash,'full_response.article_type':'history_lesson',path:previous_photos},
        {'$set':{path:fact['history_lesson']['photos'],
                 'full_response.history_media.photo_plan_version':1,
                 'full_response.history_media.photo_plan_source':fact.get('history_media',{}).get('photo_plan_source','fallback')}})
    return result.matched_count==1


def save_politics_photo_plan(content_hash: str, fact: dict, previous_photos=None) -> bool:
    """Persist a repair only against the exact plan this worker read."""
    path='full_response.indian_politics_lesson.photos'
    result=get_db()[cfg.DAILY_FACTS_COLLECTION].update_one({
        'content_hash':content_hash,'full_response.article_type':'indian_politics_lesson',path:previous_photos},
        {'$set':{path:fact['indian_politics_lesson']['photos'],
                 'full_response.indian_politics_media.photo_plan_version':1,
                 'full_response.indian_politics_media.photo_plan_source':fact.get('indian_politics_media',{}).get('photo_plan_source','fallback')}})
    return result.matched_count==1
