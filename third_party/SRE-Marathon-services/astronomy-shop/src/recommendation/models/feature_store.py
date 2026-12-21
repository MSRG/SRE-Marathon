#!/usr/bin/python
"""
Feature Store for User and Item Features
Provides fast feature retrieval for online inference
"""

import numpy as np
from typing import Dict, Optional, List
import json
import os
import hashlib


class FeatureStore:
    """
    Lightweight in-memory feature store.
    In production, this would be backed by Redis or similar.
    """
    
    def __init__(self, cache_dir: str = "./feature_cache"):
        """
        Initialize feature store.
        
        Args:
            cache_dir: Directory to cache features
        """
        self.cache_dir = cache_dir
        self.user_features: Dict[str, np.ndarray] = {}
        self.item_features: Dict[str, np.ndarray] = {}
        
        os.makedirs(cache_dir, exist_ok=True)
        self._load_cached_features()
    
    def _get_cache_path(self, feature_type: str) -> str:
        """Get cache file path"""
        return os.path.join(self.cache_dir, f"{feature_type}_features.json")
    
    def _load_cached_features(self):
        """Load features from cache"""
        for feature_type in ['user', 'item']:
            cache_path = self._get_cache_path(feature_type)
            if os.path.exists(cache_path):
                try:
                    with open(cache_path, 'r') as f:
                        data = json.load(f)
                    
                    feature_dict = self.user_features if feature_type == 'user' else self.item_features
                    for key, value in data.items():
                        feature_dict[key] = np.array(value)
                    
                    print(f"✓ Loaded {len(feature_dict)} {feature_type} features from cache")
                except Exception as e:
                    print(f"Warning: Could not load {feature_type} features: {e}")
    
    def _save_features_to_cache(self, feature_type: str):
        """Save features to cache"""
        cache_path = self._get_cache_path(feature_type)
        feature_dict = self.user_features if feature_type == 'user' else self.item_features
        
        # Convert numpy arrays to lists for JSON serialization
        data = {k: v.tolist() for k, v in feature_dict.items()}
        
        with open(cache_path, 'w') as f:
            json.dump(data, f)
    
    def get_user_features(self, user_id: str, default_dim: int = 32) -> np.ndarray:
        """
        Get user features.
        
        Args:
            user_id: User identifier
            default_dim: Default feature dimension if user not found
            
        Returns:
            User feature vector
        """
        if user_id in self.user_features:
            return self.user_features[user_id]
        
        # Generate default features based on user_id hash
        features = self._generate_default_user_features(user_id, default_dim)
        self.user_features[user_id] = features
        return features
    
    def get_item_features(self, item_id: str, default_dim: int = 32) -> np.ndarray:
        """
        Get item features.
        
        Args:
            item_id: Item identifier
            default_dim: Default feature dimension if item not found
            
        Returns:
            Item feature vector
        """
        if item_id in self.item_features:
            return self.item_features[item_id]
        
        # Generate default features based on item_id hash
        features = self._generate_default_item_features(item_id, default_dim)
        self.item_features[item_id] = features
        return features
    
    def _generate_default_user_features(self, user_id: str, dim: int) -> np.ndarray:
        """Generate default user features from user_id"""
        # Use hash for reproducible random features
        seed = int(hashlib.md5(user_id.encode()).hexdigest(), 16) % (2**32)
        np.random.seed(seed)
        features = np.random.randn(dim).astype(np.float32) * 0.1
        return features
    
    def _generate_default_item_features(self, item_id: str, dim: int) -> np.ndarray:
        """Generate default item features from item_id"""
        # Use hash for reproducible random features
        seed = int(hashlib.md5(item_id.encode()).hexdigest(), 16) % (2**32)
        np.random.seed(seed)
        features = np.random.randn(dim).astype(np.float32) * 0.1
        return features
    
    def set_user_features(self, user_id: str, features: np.ndarray):
        """Store user features"""
        self.user_features[user_id] = features
        self._save_features_to_cache('user')
    
    def set_item_features(self, item_id: str, features: np.ndarray):
        """Store item features"""
        self.item_features[item_id] = features
        self._save_features_to_cache('item')
    
    def batch_get_item_features(self, item_ids: List[str], default_dim: int = 32) -> np.ndarray:
        """
        Get features for multiple items.
        
        Args:
            item_ids: List of item identifiers
            default_dim: Default feature dimension
            
        Returns:
            Item features array [num_items, feature_dim]
        """
        features_list = []
        for item_id in item_ids:
            features_list.append(self.get_item_features(item_id, default_dim))
        
        return np.array(features_list)
    
    def initialize_item_catalog(self, item_ids: List[str], feature_dim: int = 32):
        """
        Initialize features for item catalog.
        
        Args:
            item_ids: List of all item IDs
            feature_dim: Feature dimension
        """
        for item_id in item_ids:
            if item_id not in self.item_features:
                self.get_item_features(item_id, feature_dim)
        
        self._save_features_to_cache('item')
        print(f"✓ Initialized features for {len(item_ids)} items")