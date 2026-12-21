"""
Online Data Collection and Management System.

Handles:
- Real-time interaction event collection
- Training data generation with negative sampling
- Data storage in PostgreSQL
- Kafka streaming for real-time updates
- Synthetic data generation for cold start
"""
import os
import json
import logging
import random
import string
import threading
import time
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Any, Generator
from collections import defaultdict
from queue import Queue, Empty
import hashlib
import uuid

from config import DataCollectorConfig, config
from schemas import (
    UserInteraction, 
    InteractionType, 
    TrainingSample,
    UserFeatures,
    ItemFeatures
)

logger = logging.getLogger(__name__)


class InteractionBuffer:
    """Thread-safe buffer for collecting interactions before batch processing."""
    
    def __init__(self, max_size: int = 10000, flush_interval: int = 60):
        self._buffer: List[UserInteraction] = []
        self._lock = threading.RLock()
        self._max_size = max_size
        self._flush_interval = flush_interval
        self._last_flush = datetime.utcnow()
    
    def add(self, interaction: UserInteraction):
        """Add an interaction to the buffer."""
        with self._lock:
            self._buffer.append(interaction)
            
            # Check if we should flush
            if len(self._buffer) >= self._max_size:
                return self.flush()
            
            if (datetime.utcnow() - self._last_flush).total_seconds() >= self._flush_interval:
                return self.flush()
        
        return []
    
    def flush(self) -> List[UserInteraction]:
        """Flush and return all buffered interactions."""
        with self._lock:
            interactions = self._buffer.copy()
            self._buffer.clear()
            self._last_flush = datetime.utcnow()
            return interactions
    
    def size(self) -> int:
        """Get current buffer size."""
        with self._lock:
            return len(self._buffer)


class NegativeSampler:
    """
    Generates negative samples for training.
    
    Strategies:
    - Random: Uniformly random items
    - Popular: Sample from popular items (harder negatives)
    - In-batch: Use other positives in the same batch
    """
    
    def __init__(
        self,
        all_item_ids: List[str],
        item_popularity: Optional[Dict[str, float]] = None
    ):
        self.all_item_ids = all_item_ids
        self.item_popularity = item_popularity or {}
        
        # Precompute popularity-weighted sampling distribution
        if self.item_popularity:
            total_pop = sum(self.item_popularity.values())
            self.popularity_probs = [
                self.item_popularity.get(item_id, 1.0) / total_pop
                for item_id in self.all_item_ids
            ]
        else:
            self.popularity_probs = None
    
    def sample_random(
        self,
        num_samples: int,
        exclude_ids: Optional[set] = None
    ) -> List[str]:
        """Sample random negative items."""
        exclude_ids = exclude_ids or set()
        candidates = [iid for iid in self.all_item_ids if iid not in exclude_ids]
        
        if len(candidates) <= num_samples:
            return candidates
        
        return random.sample(candidates, num_samples)
    
    def sample_popular(
        self,
        num_samples: int,
        exclude_ids: Optional[set] = None
    ) -> List[str]:
        """Sample negative items weighted by popularity (harder negatives)."""
        exclude_ids = exclude_ids or set()
        
        if not self.item_popularity:
            return self.sample_random(num_samples, exclude_ids)
        
        # Filter and renormalize
        candidates = []
        probs = []
        for item_id, prob in zip(self.all_item_ids, self.popularity_probs):
            if item_id not in exclude_ids:
                candidates.append(item_id)
                probs.append(prob)
        
        if len(candidates) <= num_samples:
            return candidates
        
        # Renormalize
        total = sum(probs)
        probs = [p / total for p in probs]
        
        # Sample without replacement
        indices = random.choices(range(len(candidates)), weights=probs, k=num_samples * 2)
        seen = set()
        result = []
        for idx in indices:
            if idx not in seen:
                result.append(candidates[idx])
                seen.add(idx)
                if len(result) >= num_samples:
                    break
        
        return result
    
    def update_item_pool(self, all_item_ids: List[str], item_popularity: Dict[str, float] = None):
        """Update the item pool for negative sampling."""
        self.all_item_ids = all_item_ids
        if item_popularity:
            self.item_popularity = item_popularity
            total_pop = sum(self.item_popularity.values())
            self.popularity_probs = [
                self.item_popularity.get(item_id, 1.0) / total_pop
                for item_id in self.all_item_ids
            ]


class TrainingDataGenerator:
    """
    Generates training samples from user interactions.
    """
    
    def __init__(
        self,
        negative_sampler: NegativeSampler,
        num_negatives: int = 5,
        interaction_weights: Optional[Dict[InteractionType, float]] = None
    ):
        self.negative_sampler = negative_sampler
        self.num_negatives = num_negatives
        
        # Weights for different interaction types
        self.interaction_weights = interaction_weights or {
            InteractionType.VIEW: 0.2,
            InteractionType.CLICK: 0.5,
            InteractionType.ADD_TO_CART: 0.8,
            InteractionType.PURCHASE: 1.0,
            InteractionType.RATING: 0.7,
        }
    
    def generate_samples(
        self,
        interactions: List[UserInteraction],
        user_history: Optional[Dict[str, set]] = None
    ) -> List[TrainingSample]:
        """
        Generate training samples from interactions.
        
        Args:
            interactions: List of user interactions
            user_history: Optional dict of user_id -> set of interacted item_ids
        
        Returns:
            List of training samples
        """
        samples = []
        user_history = user_history or defaultdict(set)
        
        for interaction in interactions:
            # Get weight based on interaction type
            weight = self.interaction_weights.get(interaction.interaction_type, 0.5)
            
            # Skip very low weight interactions sometimes
            if weight < 0.3 and random.random() > weight:
                continue
            
            # Get items to exclude from negative sampling
            exclude_ids = user_history.get(interaction.user_id, set())
            exclude_ids.add(interaction.item_id)
            
            # Sample negatives
            negative_ids = self.negative_sampler.sample_popular(
                self.num_negatives,
                exclude_ids
            )
            
            # Create sample
            sample = TrainingSample(
                user_id=interaction.user_id,
                positive_item_id=interaction.item_id,
                negative_item_ids=negative_ids,
                sample_weight=weight,
                timestamp=interaction.timestamp,
                interaction_type=interaction.interaction_type
            )
            
            samples.append(sample)
            
            # Update history
            user_history[interaction.user_id].add(interaction.item_id)
        
        return samples


class SyntheticDataGenerator:
    """
    Generates synthetic user interaction data for cold start and testing.
    """
    
    def __init__(
        self,
        num_users: int = 10000,
        num_items: int = 1000,
        num_categories: int = 20,
        num_brands: int = 100
    ):
        self.num_users = num_users
        self.num_items = num_items
        self.num_categories = num_categories
        self.num_brands = num_brands
        
        # Generate static item catalog
        self.categories = [f"category_{i}" for i in range(num_categories)]
        self.brands = [f"brand_{i}" for i in range(num_brands)]
        
        # Generate items with features
        self.items = self._generate_items()
        
        # Generate users with preferences
        self.users = self._generate_users()
        
        # Track generated interactions for user history
        self.user_interaction_history: Dict[str, List[str]] = defaultdict(list)
    
    def _generate_items(self) -> Dict[str, ItemFeatures]:
        """Generate synthetic item catalog."""
        items = {}
        
        for i in range(self.num_items):
            item_id = f"ITEM_{i:06d}"
            category = random.choice(self.categories)
            brand = random.choice(self.brands)
            
            # Generate correlated features
            base_price = random.uniform(5, 500)
            popularity = random.paretovariate(1.5)  # Power law distribution
            
            items[item_id] = ItemFeatures(
                item_id=item_id,
                name=f"Product {i}",
                category=category,
                subcategory=f"{category}_sub_{random.randint(0, 4)}",
                brand=brand,
                price=round(base_price, 2),
                original_price=round(base_price * random.uniform(1.0, 1.5), 2),
                discount_percentage=random.uniform(0, 0.3),
                total_views=int(popularity * 100),
                total_purchases=int(popularity * 10),
                avg_rating=random.uniform(3.0, 5.0),
                num_ratings=int(popularity * 20),
                days_since_added=random.randint(0, 365),
                is_new=random.random() < 0.1,
                is_trending=random.random() < 0.05
            )
        
        return items
    
    def _generate_users(self) -> Dict[str, UserFeatures]:
        """Generate synthetic user profiles."""
        users = {}
        
        for i in range(self.num_users):
            user_id = f"USER_{i:08d}"
            
            # User preferences - each user prefers 2-5 categories
            num_preferred = random.randint(2, 5)
            preferred_categories = random.sample(self.categories, num_preferred)
            
            # Generate correlated behavior features
            activity_level = random.paretovariate(1.2)
            
            users[user_id] = UserFeatures(
                user_id=user_id,
                age_bucket=random.randint(1, 7),  # Age buckets: 18-24, 25-34, etc.
                gender=random.choice(['M', 'F', 'O', None]),
                location=f"region_{random.randint(0, 50)}",
                total_purchases=int(activity_level * 5),
                total_views=int(activity_level * 50),
                avg_session_duration=random.uniform(60, 1800),
                days_since_last_purchase=random.randint(-1, 90),
                preferred_categories=preferred_categories,
                preferred_price_range=(
                    random.uniform(10, 100),
                    random.uniform(100, 500)
                ),
                recent_views=[],
                recent_purchases=[],
                session_items=[]
            )
        
        return users
    
    def generate_interactions(
        self,
        num_interactions: int = 100000,
        time_range_days: int = 30
    ) -> List[UserInteraction]:
        """
        Generate synthetic user interactions.
        
        Uses a realistic model where:
        - Users interact more with items in their preferred categories
        - Popular items get more interactions
        - Interactions follow a temporal pattern
        """
        interactions = []
        
        # Precompute item popularity weights
        item_ids = list(self.items.keys())
        item_weights = [
            self.items[iid].total_views + self.items[iid].total_purchases * 10
            for iid in item_ids
        ]
        total_weight = sum(item_weights)
        item_probs = [w / total_weight for w in item_weights]
        
        user_ids = list(self.users.keys())
        
        start_time = datetime.utcnow() - timedelta(days=time_range_days)
        
        for _ in range(num_interactions):
            # Sample user
            user_id = random.choice(user_ids)
            user = self.users[user_id]
            
            # Sample item - mix of preference-based and random
            if random.random() < 0.7 and user.preferred_categories:
                # Sample from preferred categories
                preferred_items = [
                    iid for iid, item in self.items.items()
                    if item.category in user.preferred_categories
                ]
                if preferred_items:
                    item_id = random.choice(preferred_items)
                else:
                    item_id = random.choices(item_ids, weights=item_probs, k=1)[0]
            else:
                # Random based on popularity
                item_id = random.choices(item_ids, weights=item_probs, k=1)[0]
            
            # Determine interaction type based on funnel
            rand = random.random()
            if rand < 0.7:
                interaction_type = InteractionType.VIEW
            elif rand < 0.85:
                interaction_type = InteractionType.CLICK
            elif rand < 0.95:
                interaction_type = InteractionType.ADD_TO_CART
            elif rand < 0.98:
                interaction_type = InteractionType.PURCHASE
            else:
                interaction_type = InteractionType.RATING
            
            # Generate timestamp
            timestamp = start_time + timedelta(
                seconds=random.randint(0, time_range_days * 24 * 3600)
            )
            
            interaction = UserInteraction(
                user_id=user_id,
                item_id=item_id,
                interaction_type=interaction_type,
                timestamp=timestamp,
                session_id=f"session_{hashlib.md5(f'{user_id}_{timestamp.date()}'.encode()).hexdigest()[:8]}",
                device_type=random.choice(['mobile', 'desktop', 'tablet']),
                platform=random.choice(['ios', 'android', 'web']),
                duration_seconds=random.uniform(5, 300) if interaction_type == InteractionType.VIEW else None,
                rating_value=random.uniform(1, 5) if interaction_type == InteractionType.RATING else None,
                position_in_list=random.randint(1, 20) if interaction_type == InteractionType.CLICK else None,
                price_at_interaction=self.items[item_id].price
            )
            
            interactions.append(interaction)
            
            # Track history
            self.user_interaction_history[user_id].append(item_id)
        
        # Sort by timestamp
        interactions.sort(key=lambda x: x.timestamp)
        
        return interactions
    
    def get_user_history(self) -> Dict[str, set]:
        """Get user interaction history as sets."""
        return {
            user_id: set(items)
            for user_id, items in self.user_interaction_history.items()
        }
    
    def get_item_ids(self) -> List[str]:
        """Get all item IDs."""
        return list(self.items.keys())
    
    def get_user_ids(self) -> List[str]:
        """Get all user IDs."""
        return list(self.users.keys())
    
    def get_item_popularity(self) -> Dict[str, float]:
        """Get item popularity scores."""
        return {
            item_id: item.total_views + item.total_purchases * 10
            for item_id, item in self.items.items()
        }


class DataCollector:
    """
    Main data collection orchestrator.
    
    Handles:
    - Real-time interaction ingestion
    - Training data generation
    - Data persistence
    """
    
    def __init__(self, collector_config: DataCollectorConfig = None):
        self.config = collector_config or config.data_collector
        
        # Interaction buffer
        self.buffer = InteractionBuffer(
            max_size=self.config.batch_size,
            flush_interval=self.config.flush_interval_seconds
        )
        
        # Initialize synthetic data generator for bootstrapping
        self.synthetic_generator = SyntheticDataGenerator()
        
        # Initialize negative sampler with synthetic items
        self.negative_sampler = NegativeSampler(
            all_item_ids=self.synthetic_generator.get_item_ids(),
            item_popularity=self.synthetic_generator.get_item_popularity()
        )
        
        # Training data generator
        self.training_generator = TrainingDataGenerator(
            negative_sampler=self.negative_sampler,
            num_negatives=5
        )
        
        # Storage for training samples
        self._training_samples: List[TrainingSample] = []
        self._samples_lock = threading.RLock()
        
        # Background processing
        self._running = False
        self._processor_thread: Optional[threading.Thread] = None
        
        # PostgreSQL connection (optional)
        self._db_connection = None
        
        # Kafka producer (optional)
        self._kafka_producer = None
        
        logger.info("Data collector initialized")
    
    def start(self):
        """Start the data collector."""
        self._running = True
        self._processor_thread = threading.Thread(
            target=self._background_processor,
            daemon=True
        )
        self._processor_thread.start()
        logger.info("Data collector started")
    
    def stop(self):
        """Stop the data collector."""
        self._running = False
        if self._processor_thread:
            self._processor_thread.join(timeout=10)
        logger.info("Data collector stopped")
    
    def record_interaction(self, interaction: UserInteraction):
        """Record a user interaction."""
        flushed = self.buffer.add(interaction)
        
        if flushed:
            # Process flushed interactions
            self._process_interactions(flushed)
    
    def _process_interactions(self, interactions: List[UserInteraction]):
        """Process a batch of interactions."""
        if not interactions:
            return
        
        # Generate training samples
        user_history = self.synthetic_generator.get_user_history()
        samples = self.training_generator.generate_samples(interactions, user_history)
        
        # Store samples
        with self._samples_lock:
            self._training_samples.extend(samples)
            
            # Keep only recent samples (rolling window)
            max_samples = 1000000
            if len(self._training_samples) > max_samples:
                self._training_samples = self._training_samples[-max_samples:]
        
        logger.info(f"Processed {len(interactions)} interactions, generated {len(samples)} training samples")
    
    def _background_processor(self):
        """Background thread for periodic processing."""
        while self._running:
            try:
                # Periodically flush buffer
                flushed = self.buffer.flush()
                if flushed:
                    self._process_interactions(flushed)
            except Exception as e:
                logger.error(f"Background processor error: {e}")
            
            time.sleep(10)
    
    def get_training_samples(
        self,
        num_samples: Optional[int] = None,
        shuffle: bool = True
    ) -> List[TrainingSample]:
        """Get training samples."""
        with self._samples_lock:
            samples = self._training_samples.copy()
        
        if shuffle:
            random.shuffle(samples)
        
        if num_samples:
            samples = samples[:num_samples]
        
        return samples
    
    def bootstrap_with_synthetic_data(
        self,
        num_interactions: int = 100000
    ) -> tuple[List[UserInteraction], List[TrainingSample]]:
        """
        Bootstrap the system with synthetic data.
        
        Returns:
            tuple of (interactions, training_samples)
        """
        logger.info(f"Generating {num_interactions} synthetic interactions...")
        
        # Generate interactions
        interactions = self.synthetic_generator.generate_interactions(num_interactions)
        
        # Generate training samples
        user_history = self.synthetic_generator.get_user_history()
        samples = self.training_generator.generate_samples(interactions, user_history)
        
        # Store
        with self._samples_lock:
            self._training_samples.extend(samples)
        
        logger.info(f"Generated {len(interactions)} interactions and {len(samples)} training samples")
        
        return interactions, samples
    
    def get_synthetic_items(self) -> Dict[str, ItemFeatures]:
        """Get synthetic item catalog."""
        return self.synthetic_generator.items
    
    def get_synthetic_users(self) -> Dict[str, UserFeatures]:
        """Get synthetic user profiles."""
        return self.synthetic_generator.users
    
    def get_all_item_ids(self) -> List[str]:
        """Get all item IDs."""
        return self.synthetic_generator.get_item_ids()
    
    def get_all_user_ids(self) -> List[str]:
        """Get all user IDs."""
        return self.synthetic_generator.get_user_ids()


class DataPipeline:
    """
    End-to-end data pipeline for training data preparation.
    """
    
    def __init__(self, data_collector: DataCollector):
        self.collector = data_collector
    
    def prepare_training_data(
        self,
        train_ratio: float = 0.8,
        val_ratio: float = 0.1
    ) -> tuple[List[TrainingSample], List[TrainingSample], List[TrainingSample]]:
        """
        Prepare train/validation/test splits.
        
        Returns:
            tuple of (train_samples, val_samples, test_samples)
        """
        all_samples = self.collector.get_training_samples(shuffle=False)
        
        # Sort by timestamp for temporal split
        all_samples.sort(key=lambda x: x.timestamp)
        
        n = len(all_samples)
        train_end = int(n * train_ratio)
        val_end = int(n * (train_ratio + val_ratio))
        
        train_samples = all_samples[:train_end]
        val_samples = all_samples[train_end:val_end]
        test_samples = all_samples[val_end:]
        
        # Shuffle train set
        random.shuffle(train_samples)
        
        logger.info(
            f"Data split: train={len(train_samples)}, "
            f"val={len(val_samples)}, test={len(test_samples)}"
        )
        
        return train_samples, val_samples, test_samples
    
    def get_feature_dicts(self) -> tuple[Dict[str, UserFeatures], Dict[str, ItemFeatures]]:
        """Get user and item feature dictionaries."""
        return (
            self.collector.get_synthetic_users(),
            self.collector.get_synthetic_items()
        )
    
    def create_id_mappings(self) -> tuple[Dict[str, int], Dict[str, int], Dict[str, int], Dict[str, int]]:
        """Create ID to index mappings for embedding layers."""
        users = self.collector.get_synthetic_users()
        items = self.collector.get_synthetic_items()
        
        user_id_mapping = {uid: i for i, uid in enumerate(users.keys())}
        item_id_mapping = {iid: i for i, iid in enumerate(items.keys())}
        
        # Collect categories and brands
        categories = set()
        brands = set()
        for item in items.values():
            categories.add(item.category)
            brands.add(item.brand)
        
        category_mapping = {cat: i for i, cat in enumerate(sorted(categories))}
        brand_mapping = {brand: i for i, brand in enumerate(sorted(brands))}
        
        return user_id_mapping, item_id_mapping, category_mapping, brand_mapping