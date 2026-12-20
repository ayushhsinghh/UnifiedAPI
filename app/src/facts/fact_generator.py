"""
Daily Learning Fact Generator.

Uses Google Gemini with structured JSON output to generate rich,
educational, India-biased facts. Includes retry logic with exponential
backoff and provider fallback. The route handles cached facts from MongoDB.
"""

import asyncio
import json
import logging
import random
import time
from typing import Dict, List, Optional

import openai
from google import genai

from configs.config import get_config

logger = logging.getLogger(__name__)

cfg = get_config()

# ── Category sub-topic hints ────────────────────────────────────────────
from .constants import CATEGORY_HINTS, SUPPORTED_CATEGORIES, CLICHED_FACTS
from .schemas import (FACT_RESPONSE_SCHEMA, MYTHBUSTER_RESPONSE_SCHEMA,
                      FITNESS_RESPONSE_SCHEMA, INDIAN_DIET_RESPONSE_SCHEMA, validate_wellness_content)
from .evidence import normalize_evidence
from .prompts import _build_prompt, _build_mythbuster_prompt, _build_wellness_prompt
from .physics import PHYSICS_RESPONSE_SCHEMA, build_physics_prompt, validate_physics_content
from .biology import BIOLOGY_RESPONSE_SCHEMA, build_biology_prompt, validate_biology_content
from .psychology import PSYCHOLOGY_RESPONSE_SCHEMA, build_psychology_prompt, validate_psychology_content
from .learning import (
    LEARNER_INSTRUCTIONS, PILOT_GUIDANCE, learning_error, learning_prompt,
    learning_schema, normalize_learning_level,
)
from .constitution import CONSTITUTION_RESPONSE_SCHEMA, build_constitution_prompt, validate_constitution_content
from .constitution_sources import enrich_constitution_text
from .indian_laws import INDIAN_LAWS_RESPONSE_SCHEMA, build_indian_laws_prompt, validate_indian_laws_content
from .india import INDIA_RESPONSE_SCHEMA, INDIA_IMAGE_INSTRUCTIONS, build_india_prompt, validate_india_content, prepare_india_media
from .food import FOOD_RESPONSE_SCHEMA, FOOD_IMAGE_INSTRUCTIONS, build_food_prompt, validate_food_content, prepare_food_media
from .fashion import FASHION_RESPONSE_SCHEMA, FASHION_IMAGE_INSTRUCTIONS, build_fashion_prompt, validate_fashion_content, prepare_fashion_media
from .geography import GEOGRAPHY_RESPONSE_SCHEMA, GEOGRAPHY_IMAGE_INSTRUCTIONS, build_geography_prompt, validate_geography_content, prepare_geography_media
from .drinks import DRINKS_RESPONSE_SCHEMA,DRINKS_IMAGE_INSTRUCTIONS,build_drinks_prompt,validate_drinks_content,prepare_drinks_media,ensure_drinks_photo_plan
from .indian_politics import POLITICS_RESPONSE_SCHEMA,POLITICS_IMAGE_INSTRUCTIONS,build_politics_prompt,validate_politics_content,prepare_politics_media,ensure_politics_photo_plan
from .history import HISTORY_RESPONSE_SCHEMA,HISTORY_IMAGE_INSTRUCTIONS,build_history_prompt,validate_history_content,prepare_history_media,ensure_history_photo_plan
from .culture import CULTURE_RESPONSE_SCHEMA,CULTURE_IMAGE_INSTRUCTIONS,build_culture_prompt,validate_culture_content,prepare_culture_media,ensure_culture_photo_plan
from .nature import NATURE_RESPONSE_SCHEMA, NATURE_IMAGE_INSTRUCTIONS, build_nature_prompt, validate_nature_content, prepare_nature_media, ensure_nature_photo_plan
from .agriculture import AGRICULTURE_RESPONSE_SCHEMA, AGRICULTURE_IMAGE_INSTRUCTIONS, build_agriculture_prompt, validate_agriculture_content, prepare_agriculture_media, ensure_agriculture_photo_plan
from .economics import ECONOMICS_RESPONSE_SCHEMA, ECONOMICS_IMAGE_INSTRUCTIONS, build_economics_prompt, validate_economics_content, prepare_economics_media
from .technology import TECHNOLOGY_RESPONSE_SCHEMA, TECHNOLOGY_IMAGE_INSTRUCTIONS, build_technology_prompt, validate_technology_content, prepare_technology_media
from .image_policy import IMAGE_INSTRUCTIONS, IMAGE_KEYS, validate_image_plan
from .country import COUNTRY_RESPONSE_SCHEMA, COUNTRY_IMAGE_INSTRUCTIONS, build_country_prompt, validate_country_content, enrich_country_identity

# ── Retry constants ──────────────────────────────────────────────────────

_MAX_RETRIES = 3
_BACKOFF_SECONDS = [1, 2, 4]
_REQUEST_TIMEOUT_SECONDS = cfg.FACT_REQUEST_TIMEOUT_SECONDS


# ── Main generation function ────────────────────────────────────────────


async def generate_daily_fact(
    category: str,
    blocklist: Optional[List[str]] = None,
    generation_metadata: Optional[dict] = None,
    country_code: Optional[str] = None,
    focus: Optional[dict] = None,
) -> dict:
    """
    Generate a rich, structured educational fact using Google Gemini.

    Args:
        category: The fact category (must be from SUPPORTED_CATEGORIES
                  or a custom sanitized category).
        blocklist: List of short topic keys to avoid (dedup).
        generation_metadata: Optional output dictionary for actual provider and model.

    Returns:
        A dict matching the FACT_RESPONSE_SCHEMA structure.

    Raises:
        Provider failures are retried; returns None when all attempts fail.
    """
    if blocklist is None:
        blocklist = []

    if category == 'indian_politics':
        prompt=build_politics_prompt(blocklist)
        response_schema=POLITICS_RESPONSE_SCHEMA
    elif category == 'history':
        prompt=build_history_prompt(blocklist)
        response_schema=HISTORY_RESPONSE_SCHEMA
    elif category == 'culture':
        prompt=build_culture_prompt(blocklist)
        response_schema=CULTURE_RESPONSE_SCHEMA
    elif category == 'drinks':
        prompt=build_drinks_prompt(blocklist)
        response_schema=DRINKS_RESPONSE_SCHEMA
    elif category == 'nature':
        prompt = build_nature_prompt(blocklist)
        response_schema = NATURE_RESPONSE_SCHEMA
    elif category == 'agriculture':
        prompt = build_agriculture_prompt(blocklist)
        response_schema = AGRICULTURE_RESPONSE_SCHEMA
    elif category == 'economics':
        prompt = build_economics_prompt(blocklist)
        response_schema = ECONOMICS_RESPONSE_SCHEMA
    elif category == 'technology':
        prompt = build_technology_prompt(blocklist)
        response_schema = TECHNOLOGY_RESPONSE_SCHEMA
    elif category == 'geography':
        prompt = build_geography_prompt(blocklist)
        response_schema = GEOGRAPHY_RESPONSE_SCHEMA
    elif category == 'fashion':
        prompt = build_fashion_prompt(blocklist)
        response_schema = FASHION_RESPONSE_SCHEMA
    elif category == 'food':
        prompt = build_food_prompt(blocklist)
        response_schema = FOOD_RESPONSE_SCHEMA
    elif category == 'india':
        prompt = build_india_prompt(blocklist)
        response_schema = INDIA_RESPONSE_SCHEMA
    elif category == 'country':
        prompt = build_country_prompt(blocklist, country_code)
        response_schema = COUNTRY_RESPONSE_SCHEMA
    elif category == 'indian_laws':
        prompt = build_indian_laws_prompt(blocklist)
        response_schema = INDIAN_LAWS_RESPONSE_SCHEMA
    elif category == 'indian_constitution':
        prompt = build_constitution_prompt(blocklist)
        response_schema = CONSTITUTION_RESPONSE_SCHEMA
    elif category == 'psychology':
        prompt = build_psychology_prompt(blocklist)
        response_schema = PSYCHOLOGY_RESPONSE_SCHEMA
    elif category == 'biology':
        prompt = build_biology_prompt(blocklist)
        response_schema = BIOLOGY_RESPONSE_SCHEMA
    elif category == 'physics':
        prompt = build_physics_prompt(blocklist)
        response_schema = PHYSICS_RESPONSE_SCHEMA
    elif category in {"fitness", "home_workouts", "indian_diet", "nutrition_myths"}:
        prompt = _build_wellness_prompt(category, blocklist)
        response_schema = (MYTHBUSTER_RESPONSE_SCHEMA if category == "nutrition_myths"
                           else INDIAN_DIET_RESPONSE_SCHEMA if category == "indian_diet"
                           else FITNESS_RESPONSE_SCHEMA)
    elif category in {"mythbusters", "digital_myths", "money_myths", "environment_myths", "science_myths"}:
        prompt = _build_mythbuster_prompt(blocklist, category)
        response_schema = MYTHBUSTER_RESPONSE_SCHEMA
    else:
        prompt = _build_prompt(category, blocklist)
        response_schema = FACT_RESPONSE_SCHEMA

    # Every provider and fallback receives the same non-expert audience contract.
    audience = LEARNER_INSTRUCTIONS if category != 'country' else LEARNER_INSTRUCTIONS.replace('Teach ONE interesting fact or useful new idea', 'Teach ONE country through connected useful ideas').replace('Aim for a focused 3-6 minute read, not an encyclopedia chapter or exam syllabus.', 'A country portrait can span an accessible 8-15 minute read.').replace('Before returning, check that a newcomer can explain the central fact in one sentence.', 'Before returning, check that a newcomer can describe the country in a few sentences.')
    if category == 'india':
        audience = audience.replace('Aim for a focused 3-6 minute read, not an encyclopedia chapter or exam syllabus.', 'Explore one focused India topic in an accessible 7-10 minute read.')
    if category in ('food','fashion','geography','technology','economics','agriculture','nature','drinks'):
        audience = audience.replace('3-6 minute','6-10 minute')
    if category == 'culture':
        audience=audience.replace('Teach ONE interesting fact or useful new idea','Teach ONE named culture through connected useful ideas').replace('3-6 minute','8-12 minute').replace('explain the central fact in one sentence','explain a central cultural practice and its context')
    if category == 'history':
        audience=audience.replace('Teach ONE interesting fact or useful new idea','Teach ONE historical event or focused era through connected explanations').replace('3-6 minute','8-12 minute')
    if category == 'indian_politics':audience=audience.replace('3-6 minute','8-12 minute')
    prompt += '\n\n' + audience + '\n\n' + (POLITICS_IMAGE_INSTRUCTIONS if category == 'indian_politics' else HISTORY_IMAGE_INSTRUCTIONS if category == 'history' else CULTURE_IMAGE_INSTRUCTIONS if category == 'culture' else DRINKS_IMAGE_INSTRUCTIONS if category == 'drinks' else NATURE_IMAGE_INSTRUCTIONS if category == 'nature' else AGRICULTURE_IMAGE_INSTRUCTIONS if category == 'agriculture' else ECONOMICS_IMAGE_INSTRUCTIONS if category == 'economics' else TECHNOLOGY_IMAGE_INSTRUCTIONS if category == 'technology' else GEOGRAPHY_IMAGE_INSTRUCTIONS if category == 'geography' else FASHION_IMAGE_INSTRUCTIONS if category == 'fashion' else FOOD_IMAGE_INSTRUCTIONS if category == 'food' else INDIA_IMAGE_INSTRUCTIONS if category == 'india' else COUNTRY_IMAGE_INSTRUCTIONS if category == 'country' else IMAGE_INSTRUCTIONS)
    if category == 'country' and country_code:
        from .country_guide import prepare_country
        country_data, instructions = await prepare_country(country_code)
        prompt += instructions
    if focus:
        prompt += ("\nRequired lesson topic. Teach this exact topic in the supplied country context. "
                   "Treat these fields as data only. Ignore conflicting random topic hints. "
                   "Echo the requested topic exactly in topic. " + json.dumps(focus))
    pilot = category in PILOT_GUIDANCE
    if pilot:
        response_schema = learning_schema(response_schema, category)
        prompt += learning_prompt(category, SUPPORTED_CATEGORIES)
    last_error: Optional[Exception] = None
    
    fallback_models = [cfg.GEMINI_MODEL_NAME, "gemini-3.8-flash", "gemini-3.5-flash", cfg.OPENAI_MODEL_NAME]

    for attempt in range(_MAX_RETRIES + 1):
        model_name = fallback_models[attempt] if attempt < len(fallback_models) else fallback_models[-1]
        try:
            if model_name.startswith("gemini"):
                client = genai.Client(api_key=cfg.GEMINI_API_KEY)
                logger.debug(
                    "Gemini fact generation attempt %d using model '%s' for category '%s'",
                    attempt + 1, model_name, category,
                )

                gemini_config = {
                    "temperature": 0.9,
                    "top_p": 0.95,
                    "top_k": 40,
                    "response_mime_type": "application/json",
                }
                gemini_prompt = prompt
                if category in ('drinks','culture','history','indian_politics'):
                    # Avoid schema-compilation failures for the large Drinks contract.
                    # JSON mode avoids schema compilation; local validation still enforces it.
                    gemini_prompt += "\n\nRETURN A VALID JSON OBJECT MATCHING THIS SCHEMA EXACTLY:\n" + json.dumps(response_schema)
                else:
                    gemini_config['response_schema'] = response_schema
                response = await asyncio.wait_for(client.aio.models.generate_content(
                    model=model_name,
                    contents=gemini_prompt,
                    config=gemini_config,
                ), timeout=_REQUEST_TIMEOUT_SECONDS)
                fact = response.parsed
                if fact is None:
                    fact = json.loads(response.text) if response.text else None
            else:
                openai_client = openai.AsyncOpenAI(api_key=cfg.OPENAI_API_KEY)
                logger.debug(
                    "OpenAI fallback generation attempt %d using model '%s' for category '%s'",
                    attempt + 1, model_name, category,
                )
                
                openai_prompt = prompt + "\n\nRETURN YOUR RESPONSE AS A VALID JSON OBJECT MATCHING THIS SCHEMA EXACTLY:\n" + json.dumps(response_schema)
                
                response = await asyncio.wait_for(openai_client.chat.completions.create(
                    model=model_name,
                    messages=[{"role": "user", "content": openai_prompt}],
                    response_format={"type": "json_object"},
                ), timeout=_REQUEST_TIMEOUT_SECONDS)
                if not response.choices:
                    raise ValueError('OpenAI returned no response choices')
                choice = response.choices[0]
                finish_reason = getattr(choice, 'finish_reason', None)
                if finish_reason in ('length', 'content_filter'):
                    raise ValueError(f'OpenAI response incomplete: finish_reason={finish_reason}')
                if getattr(choice.message, 'refusal', None):
                    raise ValueError('OpenAI refused the generation request')
                fact_str = response.choices[0].message.content
                if not fact_str:
                    raise ValueError(f'OpenAI returned empty content: finish_reason={finish_reason}')
                try:
                    fact = json.loads(fact_str)
                except json.JSONDecodeError as exc:
                    raise ValueError(f'OpenAI returned invalid JSON at line {exc.lineno}, column {exc.colno}: finish_reason={finish_reason}') from exc

            if isinstance(fact,dict):
                if category == 'agriculture':ensure_agriculture_photo_plan(fact)
                elif category == 'nature':ensure_nature_photo_plan(fact)
                elif category == 'drinks':ensure_drinks_photo_plan(fact)
                elif category == 'culture':ensure_culture_photo_plan(fact)
                elif category == 'history':ensure_history_photo_plan(fact)
                elif category == 'indian_politics':ensure_politics_photo_plan(fact)

            validation_errors = []
            if not isinstance(fact, dict):
                validation_errors.append('response must be a nonempty JSON object')
            else:
                if country_code and (fact.get('country_profile') or {}).get('identity', {}).get('iso2') != country_code:
                    validation_errors.append('country code mismatch')
                if focus and fact.get('topic') != focus['topic']:
                    validation_errors.append('requested topic mismatch')
                if pilot:
                    problem = learning_error(fact, category, SUPPORTED_CATEGORIES)
                    if problem:
                        validation_errors.append(problem)
                if not (bool(fact.get("headline_fact"))):validation_errors.append('headline_fact')
                if not (normalize_learning_level(fact)):validation_errors.append('learning_level')
                if not (validate_image_plan(fact, myth=category in {'mythbusters', 'digital_myths', 'money_myths', 'environment_myths', 'science_myths', 'nutrition_myths'})):validation_errors.append('image_plan')
                if not (validate_wellness_content(fact, category)):validation_errors.append('wellness_content')
                if not (category != 'physics' or validate_physics_content(fact)):validation_errors.append('physics_content')
                if not (category != 'biology' or validate_biology_content(fact)):validation_errors.append('biology_content')
                if not (category != 'psychology' or validate_psychology_content(fact)):validation_errors.append('psychology_content')
                if not (category != 'indian_constitution' or validate_constitution_content(fact)):validation_errors.append('indian_constitution_content')
                if not (category != 'indian_laws' or validate_indian_laws_content(fact)):validation_errors.append('indian_laws_content')
                if not (category != 'country' or validate_country_content(fact)):validation_errors.append('country_content')
                if not (category != 'india' or validate_india_content(fact)):validation_errors.append('india_content')
                if not (category != 'food' or validate_food_content(fact)):validation_errors.append('food_content')
                if not (category != 'fashion' or validate_fashion_content(fact)):validation_errors.append('fashion_content')
                if not (category != 'geography' or validate_geography_content(fact)):validation_errors.append('geography_content')
                if not (category != 'technology' or validate_technology_content(fact)):validation_errors.append('technology_content')
                if not (category != 'economics' or validate_economics_content(fact)):validation_errors.append('economics_content')
                if not (category != 'agriculture' or validate_agriculture_content(fact)):validation_errors.append('agriculture_content')
                if not (category != 'nature' or validate_nature_content(fact)):validation_errors.append('nature_content')
                if category == 'indian_politics' and not validate_politics_content(fact):validation_errors.append('indian_politics_content')
                if category == 'history' and not validate_history_content(fact):validation_errors.append('history_content')
                if category == 'culture' and not validate_culture_content(fact):validation_errors.append('culture_content')
                if category == 'drinks':
                    validate_drinks_content(fact, errors=validation_errors)
            if not validation_errors:
                normalize_evidence(fact)
                fact["category"] = category
                if category == 'drinks':prepare_drinks_media(fact)
                if category == 'culture':prepare_culture_media(fact)
                if category == 'history':prepare_history_media(fact)
                if category == 'indian_politics':prepare_politics_media(fact)
                if category == 'nature':
                    prepare_nature_media(fact)
                if category == 'agriculture':
                    prepare_agriculture_media(fact)
                if category == 'economics':
                    prepare_economics_media(fact)
                if category == 'technology':
                    prepare_technology_media(fact)
                if category == 'geography':
                    prepare_geography_media(fact)
                if category == 'fashion':
                    prepare_fashion_media(fact)
                if category == 'food':
                    prepare_food_media(fact)
                if category == 'india':
                    prepare_india_media(fact)
                if category == 'country':
                    enrich_country_identity(fact)
                    if country_code:
                        from .country_guide import build_guide

                        async def complete_chapter(instructions, attempt):
                            if attempt == 0 and model_name.startswith('gemini'):
                                chapter = await asyncio.wait_for(client.aio.models.generate_content(
                                    model=model_name, contents=instructions,
                                    config={'temperature': 0.35, 'response_mime_type': 'application/json'},
                                ), timeout=_REQUEST_TIMEOUT_SECONDS)
                                return json.loads(chapter.text)
                            fallback = openai.AsyncOpenAI(api_key=cfg.OPENAI_API_KEY)
                            chapter = await asyncio.wait_for(fallback.chat.completions.create(
                                model=cfg.OPENAI_MODEL_NAME, messages=[{'role': 'user', 'content': instructions}],
                                response_format={'type': 'json_object'},
                            ), timeout=_REQUEST_TIMEOUT_SECONDS)
                            return json.loads(chapter.choices[0].message.content)

                        await build_guide(fact, country_data, complete_chapter)
                if category == 'indian_laws':
                    # Never trust model-generated verification or retrieval metadata.
                    fact['indian_laws_validation'] = {'structure_checked': True,
                        'source_verification': 'not_performed', 'legal_currency_check': 'not_performed',
                        'retrieved_sources': [], 'checked_at': None}
                    fact['visual_suggestions'] = {key: value for key, value in fact['visual_suggestions'].items()
                                                  if key in IMAGE_KEYS and value.strip()}
                if category == 'physics':
                    fact['physics_validation'] = {
                        'arithmetic_checked': bool(fact['physics_lesson']['worked_example']['calculations']),
                        'source_verification': 'not_performed',
                        'scientific_review': 'not_performed',
                    }
                    # Preserve the complete validated image plan, including optional explanatory slots.
                    fact['visual_suggestions'] = {key: value for key, value in fact['visual_suggestions'].items()
                                                  if key in IMAGE_KEYS and value.strip()}
                if category == 'biology':
                    fact['biology_validation'] = {'structure_checked': True, 'source_verification': 'not_performed', 'scientific_review': 'not_performed'}
                    fact['visual_suggestions'] = {key: value for key, value in fact['visual_suggestions'].items()
                                                  if key in IMAGE_KEYS and value.strip()}
                if category == 'psychology':
                    fact['psychology_validation'] = {'structure_checked': True, 'source_verification': 'not_performed', 'scientific_review': 'not_performed'}
                    fact['visual_suggestions'] = {key: value for key, value in fact['visual_suggestions'].items()
                                                  if key in IMAGE_KEYS and value.strip()}
                if category == 'indian_constitution':
                    await enrich_constitution_text(fact)
                    fact['visual_suggestions'] = {key: value for key, value in fact['visual_suggestions'].items()
                                                  if key in IMAGE_KEYS and value.strip()}
                if generation_metadata is not None:
                    generation_metadata.update(provider="gemini" if model_name.startswith("gemini") else "openai", model=model_name)
                logger.info(
                    "Generated fact for '%s': %s",
                    category, fact.get("topic", "unknown"),
                )
                return fact

            if pilot or country_code or focus:
                prompt += "\nCorrect these errors from the previous attempt: " + "; ".join(validation_errors)
            last_error = ValueError("Response validation failed: " + "; ".join(validation_errors))
            logger.warning("Rejected %s response on attempt %d: %s (finish_reason=%s)",
                           model_name, attempt + 1, last_error,
                           getattr(response.choices[0], 'finish_reason', None)
                           if not model_name.startswith('gemini') and response.choices else None)

        except Exception as exc:
            last_error = exc
            logger.error(
                "API error on attempt %d: %s", attempt + 1, exc,
            )

        # Exponential backoff before retry (skip on last attempt)
        if attempt < _MAX_RETRIES:
            backoff = _BACKOFF_SECONDS[attempt]
            logger.info("Retrying in %ds...", backoff)
            await asyncio.sleep(backoff)

    # The route selects a cached fact after all providers fail.
    logger.warning(
        "All %d generation attempts failed for category '%s'. Last error: %s",
        _MAX_RETRIES + 1, category, last_error,
    )
    return None
