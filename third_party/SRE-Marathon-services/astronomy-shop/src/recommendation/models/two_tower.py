#!/usr/bin/python
"""
Two-Tower Recommender Model
Implements user and item towers with frozen weights for fast inference
"""

import numpy as np
import pickle
from typing import Dict, List, Tuple
import os
import json


class TwoTowerModel:
    """
    Lightweight two-tower model for product recommendations.
    Uses frozen random weights for MVP - can be replaced with trained weights.
    """
    
    def __init__(
        self,
        user_feature_dim: int = 32,
        item_feature_dim: int = 32,
        embedding_dim: int = 64,
        model_path: str = None,
        use_random_weights: bool = True
    ):
        """
        Initialize two-tower model.
        
        Args:
            user_feature_dim: Dimension of user features
            item_feature_dim: Dimension of item features
            embedding_dim: Dimension of output embeddings
            model_path: Path to load pre-trained weights
            use_random_weights: Use random frozen weights for MVP
        """
        self.user_feature_dim = user_feature_dim
        self.item_feature_dim = item_feature_dim
        self.embedding_dim = embedding_dim
        self.use_random_weights = use_random_weights
        
        # Initialize or load weights
        if model_path and os.path.exists(model_path):
            self.load_weights(model_path)
        else:
            self._initialize_random_weights()
    
    def _initialize_random_weights(self):
        """Initialize random frozen weights for MVP"""
        np.random.seed(42)  # Reproducible random weights
        
        # User tower: [user_features] -> [hidden] -> [embedding]
        self.user_w1 = np.random.randn(self.user_feature_dim, 128) * 0.01
        self.user_b1 = np.zeros(128)
        self.user_w2 = np.random.randn(128, self.embedding_dim) * 0.01
        self.user_b2 = np.zeros(self.embedding_dim)
        
        # Item tower: [item_features] -> [hidden] -> [embedding]
        self.item_w1 = np.random.randn(self.item_feature_dim, 128) * 0.01
        self.item_b1 = np.zeros(128)
        self.item_w2 = np.random.randn(128, self.embedding_dim) * 0.01
        self.item_b2 = np.zeros(self.embedding_dim)
        
        print("✓ Initialized random frozen weights for two-tower model")
    
    def _relu(self, x):
        """ReLU activation"""
        return np.maximum(0, x)
    
    def _normalize(self, x):
        """L2 normalization"""
        norm = np.linalg.norm(x, axis=-1, keepdims=True)
        return x / (norm + 1e-8)
    
    def encode_user(self, user_features: np.ndarray) -> np.ndarray:
        """
        Encode user features to embedding.
        
        Args:
            user_features: User feature vector [user_feature_dim]
            
        Returns:
            User embedding [embedding_dim]
        """
        # Ensure correct shape
        if user_features.ndim == 1:
            user_features = user_features.reshape(1, -1)
        
        # Forward pass through user tower
        h1 = self._relu(np.dot(user_features, self.user_w1) + self.user_b1)
        embedding = np.dot(h1, self.user_w2) + self.user_b2
        
        # Normalize
        embedding = self._normalize(embedding)
        
        return embedding.squeeze()
    
    def encode_item(self, item_features: np.ndarray) -> np.ndarray:
        """
        Encode item features to embedding.
        
        Args:
            item_features: Item feature vector [item_feature_dim]
            
        Returns:
            Item embedding [embedding_dim]
        """
        # Ensure correct shape
        if item_features.ndim == 1:
            item_features = item_features.reshape(1, -1)
        
        # Forward pass through item tower
        h1 = self._relu(np.dot(item_features, self.item_w1) + self.item_b1)
        embedding = np.dot(h1, self.item_w2) + self.item_b2
        
        # Normalize
        embedding = self._normalize(embedding)
        
        return embedding.squeeze()
    
    def encode_items_batch(self, item_features_batch: np.ndarray) -> np.ndarray:
        """
        Encode multiple items at once.
        
        Args:
            item_features_batch: Batch of item features [batch_size, item_feature_dim]
            
        Returns:
            Item embeddings [batch_size, embedding_dim]
        """
        h1 = self._relu(np.dot(item_features_batch, self.item_w1) + self.item_b1)
        embeddings = np.dot(h1, self.item_w2) + self.item_b2
        embeddings = self._normalize(embeddings)
        return embeddings
    
    def compute_score(self, user_embedding: np.ndarray, item_embedding: np.ndarray) -> float:
        """
        Compute relevance score between user and item.
        
        Args:
            user_embedding: User embedding vector
            item_embedding: Item embedding vector
            
        Returns:
            Relevance score (dot product)
        """
        return np.dot(user_embedding, item_embedding)
    
    def save_weights(self, path: str):
        """Save model weights"""
        weights = {
            'user_w1': self.user_w1,
            'user_b1': self.user_b1,
            'user_w2': self.user_w2,
            'user_b2': self.user_b2,
            'item_w1': self.item_w1,
            'item_b1': self.item_b1,
            'item_w2': self.item_w2,
            'item_b2': self.item_b2,
            'config': {
                'user_feature_dim': self.user_feature_dim,
                'item_feature_dim': self.item_feature_dim,
                'embedding_dim': self.embedding_dim
            }
        }
        
        os.makedirs(os.path.dirname(path) if os.path.dirname(path) else '.', exist_ok=True)
        with open(path, 'wb') as f:
            pickle.dump(weights, f)
        
        print(f"✓ Saved model weights to {path}")
    
    def load_weights(self, path: str):
        """Load model weights"""
        with open(path, 'rb') as f:
            weights = pickle.load(f)
        
        self.user_w1 = weights['user_w1']
        self.user_b1 = weights['user_b1']
        self.user_w2 = weights['user_w2']
        self.user_b2 = weights['user_b2']
        self.item_w1 = weights['item_w1']
        self.item_b1 = weights['item_b1']
        self.item_w2 = weights['item_w2']
        self.item_b2 = weights['item_b2']
        
        config = weights.get('config', {})
        self.user_feature_dim = config.get('user_feature_dim', self.user_feature_dim)
        self.item_feature_dim = config.get('item_feature_dim', self.item_feature_dim)
        self.embedding_dim = config.get('embedding_dim', self.embedding_dim)
        
        print(f"✓ Loaded model weights from {path}")