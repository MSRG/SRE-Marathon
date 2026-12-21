"""
Feature Store for managing user and item features.

Supports:
- Real-time feature serving with Redis
- Feature versioning
- Feature aggregation and transformation
- Batch and online feature computation
"""
import redis
import json
import time
import threading
from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime, timedelta
from collections import defaultdict
import pickle

from config import FeatureStoreConfig, config
from schemas import UserFeatures, ItemFeatures, UserInteraction, InteractionType
from logger import ComponentLogger, log_operation

logger = ComponentLogger('feature_store')


class FeatureStore:
    """
    Feature store for real-time feature serving and management.
    """
    
    def __init__(self, feature_config: FeatureStoreConfig = None):
        self.config = feature_config or config.feature_store
        self._redis_client = None
        self._connected = False
        
        # Local cache for frequently accessed features
        self._user_cache: Dict[str, Tuple[UserFeatures, datetime]] = {}
        self._item_cache: Dict[str, Tuple[ItemFeatures, datetime]] = {}
        self._cache_lock = threading.RLock()
        
        # Feature aggregation state
        self._aggregation_windows = {
            '1h': timedelta(hours=1),
            '24h': timedelta(hours=24),
            '7d': timedelta(days=7),
            '30d': timedelta(days=30)
        }
        
        # Background thread for cache cleanup
        self._cleanup_thread = None
        self._running = True
        
        # Metrics tracking
        self._cache_hits = 0
        self._cache_misses = 0
        self._redis_errors = 0
        
        logger.info(
            "Initializing feature store",
            redis_host=self.config.redis_host,
            redis_port=self.config.redis_port,
            disable_redis=self.config.disable_redis
        )
        
        # Initialize Redis connection
        if not self.config.disable_redis:
            self._connect_redis()
        else:
            logger.warning("Redis disabled, using local cache only")
    
    def _connect_redis(self) -> bool:
        """Connect to Redis with retry logic."""
        max_retries = 3
        retry_delay = 1.0
        
        for attempt in range(max_retries):
            try:
                logger.info(
                    f"Connecting to Redis (attempt {attempt + 1}/{max_retries})",
                    host=self.config.redis_host,
                    port=self.config.redis_port
                )
                
                self._redis_client = redis.Redis(
                    host=self.config.redis_host,
                    port=self.config.redis_port,
                    db=self.config.redis_db,
                    password=self.config.redis_password,
                    decode_responses=False,
                    socket_connect_timeout=5,
                    socket_timeout=5,
                    retry_on_timeout=True
                )
                
                # Test connection
                self._redis_client.ping()
                self._connected = True
                
                logger.info(
                    "Successfully connected to Redis",
                    host=self.config.redis_host,
                    port=self.config.redis_port
                )
                
                return True
                
            except redis.ConnectionError as e:
                logger.warning(
                    f"Redis connection failed (attempt {attempt + 1}/{max_retries})",
                    error=str(e),
                    host=self.config.redis_host,
                    port=self.config.redis_port
                )
                
                if attempt < max_retries - 1:
                    time.sleep(retry_delay)
                    retry_delay *= 2
                else:
                    logger.error(
                        "Failed to connect to Redis after all retries",
                        max_retries=max_retries,
                        error=str(e)
                    )
                    self._connected = False
                    return False
            
            except Exception as e:
                logger.error(
                    "Unexpected error connecting to Redis",
                    error_type=type(e).__name__,
                    error=str(e)
                )
                self._connected = False
                return False
        
        return False
    
    def start(self):
        """Start background threads."""
        logger.info("Starting feature store background services")
        
        self._cleanup_thread = threading.Thread(
            target=self._cache_cleanup_loop,
            daemon=True,
            name="FeatureStore-Cleanup"
        )
        self._cleanup_thread.start()
        
        logger.info("Feature store background services started")
    
    def stop(self):
        """Stop background threads."""
        logger.info("Stopping feature store")
        
        self._running = False
        if self._cleanup_thread:
            self._cleanup_thread.join(timeout=5)
        
        # Log final cache stats
        logger.info(
            "Feature store stopped",
            total_cache_hits=self._cache_hits,
            total_cache_misses=self._cache_misses,
            total_redis_errors=self._redis_errors,
            user_cache_size=len(self._user_cache),
            item_cache_size=len(self._item_cache)
        )
    
    def _cache_cleanup_loop(self):
        """Periodically clean up expired cache entries."""
        logger.debug("Cache cleanup loop started")
        
        while self._running:
            try:
                cleaned = self._cleanup_cache()
                if cleaned > 0:
                    logger.debug(
                        "Cache cleanup completed",
                        entries_removed=cleaned
                    )
            except Exception as e:
                logger.error(
                    "Cache cleanup error",
                    error_type=type(e).__name__,
                    error=str(e)
                )
            
            # Sleep for 60 seconds between cleanups
            for _ in range(60):
                if not self._running:
                    break
                time.sleep(1)
        
        logger.debug("Cache cleanup loop stopped")
    
    def _cleanup_cache(self) -> int:
        """Remove expired entries from local cache."""
        now = datetime.utcnow()
        user_ttl = timedelta(seconds=self.config.user_feature_ttl)
        item_ttl = timedelta(seconds=self.config.item_feature_ttl)
        cleaned = 0
        
        with self._cache_lock:
            # Clean user cache
            expired_users = [
                user_id for user_id, (_, timestamp) in self._user_cache.items()
                if now - timestamp > user_ttl
            ]
            for user_id in expired_users:
                del self._user_cache[user_id]
                cleaned += 1
            
            # Clean item cache
            expired_items = [
                item_id for item_id, (_, timestamp) in self._item_cache.items()
                if now - timestamp > item_ttl
            ]
            for item_id in expired_items:
                del self._item_cache[item_id]
                cleaned += 1
            
            # Trim cache if too large
            if len(self._user_cache) > self.config.feature_cache_size:
                sorted_entries = sorted(
                    self._user_cache.items(),
                    key=lambda x: x[1][1]
                )
                trim_count = len(self._user_cache) - self.config.feature_cache_size
                for user_id, _ in sorted_entries[:trim_count]:
                    del self._user_cache[user_id]
                    cleaned += 1
                
                logger.warning(
                    "User cache trimmed due to size limit",
                    trimmed_count=trim_count,
                    max_size=self.config.feature_cache_size
                )
        
        return cleaned
    
    # ----- User Features -----
    
    def get_user_features(self, user_id: str) -> Optional[UserFeatures]:
        """Get user features from cache or Redis."""
        start_time = time.perf_counter()
        
        # Check local cache first
        with self._cache_lock:
            if user_id in self._user_cache:
                features, timestamp = self._user_cache[user_id]
                if datetime.utcnow() - timestamp < timedelta(seconds=self.config.user_feature_ttl):
                    self._cache_hits += 1
                    
                    latency_ms = (time.perf_counter() - start_time) * 1000
                    logger.debug(
                        "User features cache hit",
                        user_id=user_id,
                        latency_ms=round(latency_ms, 2),
                        source="local_cache"
                    )
                    
                    return features
        
        self._cache_misses += 1
        
        # Check Redis
        if self._connected and self._redis_client:
            try:
                key = f"user_features:{user_id}"
                data = self._redis_client.get(key)
                
                if data:
                    features = UserFeatures.from_dict(json.loads(data.decode('utf-8')))
                    
                    # Update local cache
                    with self._cache_lock:
                        self._user_cache[user_id] = (features, datetime.utcnow())
                    
                    latency_ms = (time.perf_counter() - start_time) * 1000
                    logger.debug(
                        "User features retrieved from Redis",
                        user_id=user_id,
                        latency_ms=round(latency_ms, 2),
                        source="redis"
                    )
                    
                    return features
                else:
                    logger.debug(
                        "User features not found",
                        user_id=user_id,
                        source="redis"
                    )
                    
            except redis.RedisError as e:
                self._redis_errors += 1
                logger.error(
                    "Redis error getting user features",
                    user_id=user_id,
                    error_type=type(e).__name__,
                    error=str(e),
                    total_redis_errors=self._redis_errors
                )
            except Exception as e:
                logger.error(
                    "Error getting user features",
                    user_id=user_id,
                    error_type=type(e).__name__,
                    error=str(e)
                )
        
        return None
    
    def set_user_features(self, user_features: UserFeatures):
        """Store user features in Redis and local cache."""
        start_time = time.perf_counter()
        
        try:
            # Update local cache first
            with self._cache_lock:
                self._user_cache[user_features.user_id] = (user_features, datetime.utcnow())
            
            # Update Redis
            if self._connected and self._redis_client:
                key = f"user_features:{user_features.user_id}"
                data = json.dumps(user_features.to_dict())
                
                self._redis_client.setex(
                    key,
                    self.config.user_feature_ttl,
                    data.encode('utf-8')
                )
                
                latency_ms = (time.perf_counter() - start_time) * 1000
                logger.debug(
                    "User features stored",
                    user_id=user_features.user_id,
                    latency_ms=round(latency_ms, 2)
                )
                
        except redis.RedisError as e:
            self._redis_errors += 1
            logger.error(
                "Redis error storing user features",
                user_id=user_features.user_id,
                error_type=type(e).__name__,
                error=str(e)
            )
        except Exception as e:
            logger.error(
                "Error storing user features",
                user_id=user_features.user_id,
                error_type=type(e).__name__,
                error=str(e)
            )
    
    def get_user_features_batch(self, user_ids: List[str]) -> Dict[str, UserFeatures]:
        """Get features for multiple users efficiently."""
        start_time = time.perf_counter()
        result = {}
        missing_ids = []
        
        # Check local cache
        with self._cache_lock:
            for user_id in user_ids:
                if user_id in self._user_cache:
                    features, timestamp = self._user_cache[user_id]
                    if datetime.utcnow() - timestamp < timedelta(seconds=self.config.user_feature_ttl):
                        result[user_id] = features
                        self._cache_hits += 1
                    else:
                        missing_ids.append(user_id)
                        self._cache_misses += 1
                else:
                    missing_ids.append(user_id)
                    self._cache_misses += 1
        
        # Fetch missing from Redis
        if missing_ids and self._connected and self._redis_client:
            try:
                keys = [f"user_features:{uid}" for uid in missing_ids]
                values = self._redis_client.mget(keys)
                
                with self._cache_lock:
                    for user_id, value in zip(missing_ids, values):
                        if value:
                            features = UserFeatures.from_dict(json.loads(value.decode('utf-8')))
                            result[user_id] = features
                            self._user_cache[user_id] = (features, datetime.utcnow())
                            
            except redis.RedisError as e:
                self._redis_errors += 1
                logger.error(
                    "Redis error batch getting user features",
                    requested_count=len(user_ids),
                    missing_count=len(missing_ids),
                    error=str(e)
                )
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "Batch user features retrieved",
            requested=len(user_ids),
            found=len(result),
            from_cache=len(user_ids) - len(missing_ids),
            from_redis=len(result) - (len(user_ids) - len(missing_ids)),
            latency_ms=round(latency_ms, 2)
        )
        
        return result
    
    def update_user_features_from_interaction(
        self,
        user_id: str,
        interaction: UserInteraction
    ):
        """Update user features based on a new interaction."""
        start_time = time.perf_counter()
        
        features = self.get_user_features(user_id)
        is_new_user = features is None
        
        if is_new_user:
            features = UserFeatures(user_id=user_id)
            logger.info(
                "Created new user profile",
                user_id=user_id,
                trigger_interaction=interaction.interaction_type.value
            )
        
        # Update based on interaction type
        if interaction.interaction_type == InteractionType.VIEW:
            features.total_views += 1
            features.recent_views = [interaction.item_id] + features.recent_views[:19]
            features.session_items.append(interaction.item_id)
            
        elif interaction.interaction_type == InteractionType.PURCHASE:
            features.total_purchases += 1
            features.recent_purchases = [interaction.item_id] + features.recent_purchases[:9]
            features.days_since_last_purchase = 0
            
        elif interaction.interaction_type == InteractionType.ADD_TO_CART:
            pass
        
        features.last_updated = datetime.utcnow()
        
        # Save updated features
        self.set_user_features(features)
        
        # Update aggregated features
        self._update_user_aggregates(user_id, interaction)
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "User features updated from interaction",
            user_id=user_id,
            interaction_type=interaction.interaction_type.value,
            item_id=interaction.item_id,
            is_new_user=is_new_user,
            latency_ms=round(latency_ms, 2)
        )
    
    def _update_user_aggregates(self, user_id: str, interaction: UserInteraction):
        """Update aggregated user features."""
        if not self._connected or not self._redis_client:
            return
        
        try:
            for window_name, window_duration in self._aggregation_windows.items():
                key = f"user_agg:{user_id}:{window_name}:{interaction.interaction_type.value}"
                
                self._redis_client.zadd(
                    key,
                    {interaction.item_id: interaction.timestamp.timestamp()}
                )
                
                cutoff = (interaction.timestamp - window_duration).timestamp()
                self._redis_client.zremrangebyscore(key, '-inf', cutoff)
                self._redis_client.expire(key, int(window_duration.total_seconds()) + 3600)
                
        except redis.RedisError as e:
            self._redis_errors += 1
            logger.warning(
                "Failed to update user aggregates",
                user_id=user_id,
                error=str(e)
            )
    
    # ----- Item Features -----
    
    def get_item_features(self, item_id: str) -> Optional[ItemFeatures]:
        """Get item features from cache or Redis."""
        start_time = time.perf_counter()
        
        # Check local cache
        with self._cache_lock:
            if item_id in self._item_cache:
                features, timestamp = self._item_cache[item_id]
                if datetime.utcnow() - timestamp < timedelta(seconds=self.config.item_feature_ttl):
                    self._cache_hits += 1
                    return features
        
        self._cache_misses += 1
        
        # Check Redis
        if self._connected and self._redis_client:
            try:
                key = f"item_features:{item_id}"
                data = self._redis_client.get(key)
                
                if data:
                    features = ItemFeatures.from_dict(json.loads(data.decode('utf-8')))
                    
                    with self._cache_lock:
                        self._item_cache[item_id] = (features, datetime.utcnow())
                    
                    return features
                    
            except redis.RedisError as e:
                self._redis_errors += 1
                logger.error(
                    "Redis error getting item features",
                    item_id=item_id,
                    error=str(e)
                )
        
        return None
    
    def set_item_features(self, item_features: ItemFeatures):
        """Store item features in Redis and local cache."""
        try:
            with self._cache_lock:
                self._item_cache[item_features.item_id] = (item_features, datetime.utcnow())
            
            if self._connected and self._redis_client:
                key = f"item_features:{item_features.item_id}"
                data = json.dumps(item_features.to_dict())
                
                self._redis_client.setex(
                    key,
                    self.config.item_feature_ttl,
                    data.encode('utf-8')
                )
                
        except redis.RedisError as e:
            self._redis_errors += 1
            logger.error(
                "Redis error storing item features",
                item_id=item_features.item_id,
                error=str(e)
            )
    
    def get_item_features_batch(self, item_ids: List[str]) -> Dict[str, ItemFeatures]:
        """Get features for multiple items efficiently."""
        start_time = time.perf_counter()
        result = {}
        missing_ids = []
        
        with self._cache_lock:
            for item_id in item_ids:
                if item_id in self._item_cache:
                    features, timestamp = self._item_cache[item_id]
                    if datetime.utcnow() - timestamp < timedelta(seconds=self.config.item_feature_ttl):
                        result[item_id] = features
                        self._cache_hits += 1
                    else:
                        missing_ids.append(item_id)
                        self._cache_misses += 1
                else:
                    missing_ids.append(item_id)
                    self._cache_misses += 1
        
        if missing_ids and self._connected and self._redis_client:
            try:
                keys = [f"item_features:{iid}" for iid in missing_ids]
                values = self._redis_client.mget(keys)
                
                with self._cache_lock:
                    for item_id, value in zip(missing_ids, values):
                        if value:
                            features = ItemFeatures.from_dict(json.loads(value.decode('utf-8')))
                            result[item_id] = features
                            self._item_cache[item_id] = (features, datetime.utcnow())
                            
            except redis.RedisError as e:
                self._redis_errors += 1
                logger.error(
                    "Redis error batch getting item features",
                    requested_count=len(item_ids),
                    error=str(e)
                )
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "Batch item features retrieved",
            requested=len(item_ids),
            found=len(result),
            latency_ms=round(latency_ms, 2)
        )
        
        return result
    
    def update_item_features_from_interaction(
        self,
        item_id: str,
        interaction: UserInteraction
    ):
        """Update item features based on a new interaction."""
        features = self.get_item_features(item_id)
        
        if features is None:
            features = ItemFeatures(item_id=item_id)
            logger.debug(
                "Created new item profile",
                item_id=item_id
            )
        
        if interaction.interaction_type == InteractionType.VIEW:
            features.total_views += 1
        elif interaction.interaction_type == InteractionType.PURCHASE:
            features.total_purchases += 1
        elif interaction.interaction_type == InteractionType.RATING:
            if interaction.rating_value is not None:
                n = features.num_ratings
                features.avg_rating = (features.avg_rating * n + interaction.rating_value) / (n + 1)
                features.num_ratings = n + 1
        
        features.last_updated = datetime.utcnow()
        features.is_trending = self._check_if_trending(item_id)
        
        self.set_item_features(features)
    
    def _check_if_trending(self, item_id: str) -> bool:
        """Check if an item is trending based on recent activity."""
        if not self._connected or not self._redis_client:
            return False
        
        try:
            key = f"item_agg:{item_id}:1h:view"
            recent_views = self._redis_client.zcard(key)
            return recent_views > 100
        except Exception:
            return False
    
    # ----- Embedding Storage -----
    
    def get_user_embedding(self, user_id: str) -> Optional[List[float]]:
        """Get user embedding from store."""
        try:
            key = f"user_embedding:{user_id}"
            
            if self._connected and self._redis_client:
                data = self._redis_client.get(key)
                if data:
                    return pickle.loads(data)
        except Exception as e:
            logger.error(
                "Error getting user embedding",
                user_id=user_id,
                error=str(e)
            )
        return None
    
    def set_user_embedding(self, user_id: str, embedding: List[float], ttl: int = 3600):
        """Store user embedding."""
        try:
            if self._connected and self._redis_client:
                key = f"user_embedding:{user_id}"
                self._redis_client.setex(key, ttl, pickle.dumps(embedding))
        except Exception as e:
            logger.error(
                "Error setting user embedding",
                user_id=user_id,
                error=str(e)
            )
    
    def get_item_embedding(self, item_id: str) -> Optional[List[float]]:
        """Get item embedding from store."""
        try:
            if self._connected and self._redis_client:
                key = f"item_embedding:{item_id}"
                data = self._redis_client.get(key)
                if data:
                    return pickle.loads(data)
        except Exception as e:
            logger.error(
                "Error getting item embedding",
                item_id=item_id,
                error=str(e)
            )
        return None
    
    def set_item_embedding(self, item_id: str, embedding: List[float]):
        """Store item embedding."""
        try:
            if self._connected and self._redis_client:
                key = f"item_embedding:{item_id}"
                self._redis_client.setex(
                    key,
                    self.config.item_feature_ttl,
                    pickle.dumps(embedding)
                )
        except Exception as e:
            logger.error(
                "Error setting item embedding",
                item_id=item_id,
                error=str(e)
            )
    
    # ----- Popular Items -----
    
    def get_popular_items(self, category: Optional[str] = None, limit: int = 100) -> List[str]:
        """Get popular items, optionally filtered by category."""
        try:
            if self._connected and self._redis_client:
                if category:
                    key = f"popular_items:{category}"
                else:
                    key = "popular_items:all"
                
                items = self._redis_client.zrevrange(key, 0, limit - 1)
                result = [item.decode('utf-8') for item in items]
                
                logger.debug(
                    "Retrieved popular items",
                    category=category,
                    count=len(result)
                )
                
                return result
        except Exception as e:
            logger.error(
                "Error getting popular items",
                category=category,
                error=str(e)
            )
        return []
    
    def update_popular_items(self, item_id: str, category: str, score: float = 1.0):
        """Update popular items scores."""
        try:
            if self._connected and self._redis_client:
                self._redis_client.zincrby("popular_items:all", score, item_id)
                self._redis_client.zincrby(f"popular_items:{category}", score, item_id)
                
                # Trim to keep only top items
                self._redis_client.zremrangebyrank("popular_items:all", 0, -1001)
                self._redis_client.zremrangebyrank(f"popular_items:{category}", 0, -501)
        except Exception as e:
            logger.warning(
                "Error updating popular items",
                item_id=item_id,
                error=str(e)
            )
    
    # ----- Health Check -----
    
    def health_check(self) -> bool:
        """Check if feature store is healthy."""
        if self.config.disable_redis:
            logger.debug("Health check: Redis disabled, using local cache")
            return True
        
        try:
            if self._redis_client:
                self._redis_client.ping()
                logger.debug(
                    "Health check passed",
                    cache_hits=self._cache_hits,
                    cache_misses=self._cache_misses,
                    redis_errors=self._redis_errors
                )
                return True
        except Exception as e:
            logger.error(
                "Health check failed",
                error_type=type(e).__name__,
                error=str(e)
            )
        
        return False
    
    def get_stats(self) -> Dict[str, Any]:
        """Get feature store statistics."""
        return {
            'connected': self._connected,
            'cache_hits': self._cache_hits,
            'cache_misses': self._cache_misses,
            'redis_errors': self._redis_errors,
            'user_cache_size': len(self._user_cache),
            'item_cache_size': len(self._item_cache),
            'cache_hit_rate': self._cache_hits / max(self._cache_hits + self._cache_misses, 1)
        }