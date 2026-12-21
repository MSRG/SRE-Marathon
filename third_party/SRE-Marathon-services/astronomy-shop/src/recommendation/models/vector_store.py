#!/usr/bin/python
"""
Vector Store for Fast Candidate Retrieval
Implements approximate nearest neighbor search
"""

import numpy as np
from typing import List, Tuple, Dict
import pickle
import os


class VectorStore:
    """
    Lightweight vector database for ANN search.
    In production, use Qdrant, Milvus, or Faiss.
    """
    
    def __init__(self, embedding_dim: int = 64, cache_path: str = "./vector_cache"):
        """
        Initialize vector store.
        
        Args:
            embedding_dim: Dimension of embeddings
            cache_path: Path to cache vectors
        """
        self.embedding_dim = embedding_dim
        self.cache_path = cache_path
        
        # Store: item_id -> embedding
        self.item_embeddings: Dict[str, np.ndarray] = {}
        # Matrix for fast batch search [num_items, embedding_dim]
        self.embedding_matrix: np.ndarray = None
        self.item_ids: List[str] = []
        
        os.makedirs(os.path.dirname(cache_path) if os.path.dirname(cache_path) else '.', exist_ok=True)
        self._load_cache()
    
    def add_item(self, item_id: str, embedding: np.ndarray):
        """
        Add item embedding to store.
        
        Args:
            item_id: Item identifier
            embedding: Item embedding vector
        """
        self.item_embeddings[item_id] = embedding
        self._rebuild_index()
    
    def add_items_batch(self, item_ids: List[str], embeddings: np.ndarray):
        """
        Add multiple items at once.
        
        Args:
            item_ids: List of item identifiers
            embeddings: Item embeddings [num_items, embedding_dim]
        """
        for item_id, embedding in zip(item_ids, embeddings):
            self.item_embeddings[item_id] = embedding
        
        self._rebuild_index()
        print(f"✓ Added {len(item_ids)} items to vector store")
    
    def _rebuild_index(self):
        """Rebuild search index"""
        if not self.item_embeddings:
            return
        
        self.item_ids = list(self.item_embeddings.keys())
        self.embedding_matrix = np.array([
            self.item_embeddings[item_id] for item_id in self.item_ids
        ])
    
    def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = 10,
        excluded_ids: List[str] = None
    ) -> List[Tuple[str, float]]:
        """
        Search for similar items.
        
        Args:
            query_embedding: Query embedding vector
            top_k: Number of results to return
            excluded_ids: Item IDs to exclude from results
            
        Returns:
            List of (item_id, score) tuples
        """
        if self.embedding_matrix is None or len(self.item_ids) == 0:
            return []
        
        # Compute similarity scores (dot product for normalized embeddings)
        scores = np.dot(self.embedding_matrix, query_embedding)
        
        # Exclude items if specified
        if excluded_ids:
            excluded_indices = [
                i for i, item_id in enumerate(self.item_ids)
                if item_id in excluded_ids
            ]
            scores[excluded_indices] = -np.inf
        
        # Get top-k
        top_k = min(top_k, len(scores))
        top_indices = np.argpartition(scores, -top_k)[-top_k:]
        top_indices = top_indices[np.argsort(-scores[top_indices])]
        
        results = [
            (self.item_ids[idx], float(scores[idx]))
            for idx in top_indices
        ]
        
        return results
    
    def save_cache(self):
        """Save vectors to cache"""
        cache_data = {
            'item_embeddings': self.item_embeddings,
            'embedding_dim': self.embedding_dim
        }
        
        with open(self.cache_path, 'wb') as f:
            pickle.dump(cache_data, f)
        
        print(f"✓ Saved {len(self.item_embeddings)} vectors to cache")
    
    def _load_cache(self):
        """Load vectors from cache"""
        if os.path.exists(self.cache_path):
            try:
                with open(self.cache_path, 'rb') as f:
                    cache_data = pickle.load(f)
                
                self.item_embeddings = cache_data.get('item_embeddings', {})
                self._rebuild_index()
                
                print(f"✓ Loaded {len(self.item_embeddings)} vectors from cache")
            except Exception as e:
                print(f"Warning: Could not load vector cache: {e}")
    
    def get_stats(self) -> Dict:
        """Get store statistics"""
        return {
            'num_items': len(self.item_ids),
            'embedding_dim': self.embedding_dim,
            'memory_mb': self.embedding_matrix.nbytes / (1024 * 1024) if self.embedding_matrix is not None else 0
        }