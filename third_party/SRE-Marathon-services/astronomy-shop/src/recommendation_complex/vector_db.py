"""
Vector Database for efficient candidate retrieval.

Supports multiple backends:
- Milvus
- Qdrant
- Faiss (local)
- Pinecone (cloud)
"""
import time
import threading
from typing import List, Dict, Optional, Tuple, Any
from abc import ABC, abstractmethod
import numpy as np
from datetime import datetime

from config import VectorDBConfig, config
from logger import ComponentLogger

logger = ComponentLogger('vector_db')


class VectorDBInterface(ABC):
    """Abstract interface for vector database operations."""
    
    @abstractmethod
    def create_collection(self, collection_name: str, embedding_dim: int):
        pass
    
    @abstractmethod
    def insert(self, ids: List[str], embeddings: np.ndarray, metadata: Optional[List[Dict]] = None):
        pass
    
    @abstractmethod
    def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = 100,
        filter_expr: Optional[str] = None
    ) -> Tuple[List[str], List[float]]:
        pass
    
    @abstractmethod
    def delete(self, ids: List[str]):
        pass
    
    @abstractmethod
    def update(self, ids: List[str], embeddings: np.ndarray, metadata: Optional[List[Dict]] = None):
        pass


class FaissVectorDB(VectorDBInterface):
    """
    FAISS-based vector database for local/fallback use.
    """
    
    def __init__(self, config: VectorDBConfig):
        self.config = config
        self._index = None
        self._id_map: Dict[int, str] = {}
        self._reverse_id_map: Dict[str, int] = {}
        self._metadata: Dict[str, Dict] = {}
        self._lock = threading.RLock()
        self._next_internal_id = 0
        self._initialized = False
        
        logger.info(
            "Initializing FAISS vector database",
            embedding_dim=config.embedding_dim,
            index_type=config.index_type
        )
        
        self._initialize_index()
    
    def _initialize_index(self):
        """Initialize FAISS index."""
        try:
            import faiss
            
            if self.config.index_type == 'IVF_FLAT':
                quantizer = faiss.IndexFlatIP(self.config.embedding_dim)
                self._index = faiss.IndexIVFFlat(
                    quantizer,
                    self.config.embedding_dim,
                    self.config.nlist,
                    faiss.METRIC_INNER_PRODUCT
                )
                self._needs_training = True
            else:
                self._index = faiss.IndexFlatIP(self.config.embedding_dim)
                self._needs_training = False
            
            self._initialized = True
            logger.info(
                "FAISS index initialized successfully",
                index_type=self.config.index_type,
                embedding_dim=self.config.embedding_dim,
                needs_training=self._needs_training
            )
            
        except ImportError as e:
            logger.critical(
                "FAISS not installed",
                error=str(e),
                suggestion="Install with: pip install faiss-cpu"
            )
            raise
        except Exception as e:
            logger.critical(
                "Failed to initialize FAISS index",
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def create_collection(self, collection_name: str, embedding_dim: int):
        """Create/reset the index."""
        logger.info(
            "Creating/resetting FAISS collection",
            collection_name=collection_name,
            embedding_dim=embedding_dim
        )
        
        self._initialize_index()
        self._id_map.clear()
        self._reverse_id_map.clear()
        self._metadata.clear()
        self._next_internal_id = 0
    
    def insert(
        self,
        ids: List[str],
        embeddings: np.ndarray,
        metadata: Optional[List[Dict]] = None
    ):
        """Insert vectors into FAISS."""
        import faiss
        
        start_time = time.perf_counter()
        
        with self._lock:
            try:
                embeddings = embeddings.astype(np.float32)
                faiss.normalize_L2(embeddings)
                
                # Train index if needed
                if self._needs_training and not self._index.is_trained:
                    if len(embeddings) >= self.config.nlist:
                        logger.info(
                            "Training FAISS index",
                            num_vectors=len(embeddings),
                            nlist=self.config.nlist
                        )
                        self._index.train(embeddings)
                    else:
                        logger.warning(
                            "Not enough vectors for IVF training, using flat index",
                            num_vectors=len(embeddings),
                            required=self.config.nlist
                        )
                        self._index = faiss.IndexFlatIP(self.config.embedding_dim)
                        self._needs_training = False
                
                # Add vectors
                self._index.add(embeddings)
                
                # Map IDs
                for i, item_id in enumerate(ids):
                    internal_id = self._next_internal_id + i
                    self._id_map[internal_id] = item_id
                    self._reverse_id_map[item_id] = internal_id
                    
                    if metadata:
                        self._metadata[item_id] = metadata[i]
                
                self._next_internal_id += len(ids)
                
                latency_ms = (time.perf_counter() - start_time) * 1000
                logger.info(
                    "Vectors inserted into FAISS",
                    count=len(ids),
                    total_vectors=self._index.ntotal,
                    latency_ms=round(latency_ms, 2)
                )
                
            except Exception as e:
                logger.error(
                    "Failed to insert vectors into FAISS",
                    count=len(ids),
                    error_type=type(e).__name__,
                    error=str(e)
                )
                raise
    
    def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = 100,
        filter_expr: Optional[str] = None
    ) -> Tuple[List[str], List[float]]:
        """Search for similar vectors in FAISS."""
        import faiss
        
        start_time = time.perf_counter()
        
        with self._lock:
            if self._index.ntotal == 0:
                logger.warning(
                    "Search on empty index",
                    filter_expr=filter_expr
                )
                return [], []
            
            try:
                # Normalize query
                query = query_embedding.astype(np.float32).reshape(1, -1)
                faiss.normalize_L2(query)
                
                # Search
                k = min(top_k, self._index.ntotal)
                scores, indices = self._index.search(query, k)
                
                # Map back to IDs and filter
                result_ids = []
                result_scores = []
                
                for idx, score in zip(indices[0], scores[0]):
                    if idx >= 0 and idx in self._id_map:
                        item_id = self._id_map[idx]
                        
                        if filter_expr and item_id in self._metadata:
                            if not self._apply_filter(item_id, filter_expr):
                                continue
                        
                        result_ids.append(item_id)
                        result_scores.append(float(score))
                
                latency_ms = (time.perf_counter() - start_time) * 1000
                logger.debug(
                    "FAISS search completed",
                    top_k=top_k,
                    results_found=len(result_ids),
                    filter_applied=filter_expr is not None,
                    latency_ms=round(latency_ms, 2)
                )
                
                return result_ids, result_scores
                
            except Exception as e:
                logger.error(
                    "FAISS search failed",
                    top_k=top_k,
                    error_type=type(e).__name__,
                    error=str(e)
                )
                return [], []
    
    def _apply_filter(self, item_id: str, filter_expr: str) -> bool:
        """Apply a simple filter expression."""
        metadata = self._metadata.get(item_id, {})
        
        try:
            if "==" in filter_expr:
                field, value = filter_expr.split("==")
                field = field.strip()
                value = value.strip().strip("'\"")
                return metadata.get(field) == value
        except Exception as e:
            logger.debug(
                "Filter parsing failed",
                filter_expr=filter_expr,
                error=str(e)
            )
        
        return True
    
    def delete(self, ids: List[str]):
        """Delete vectors by ID."""
        with self._lock:
            deleted = 0
            for item_id in ids:
                if item_id in self._reverse_id_map:
                    internal_id = self._reverse_id_map[item_id]
                    del self._id_map[internal_id]
                    del self._reverse_id_map[item_id]
                    if item_id in self._metadata:
                        del self._metadata[item_id]
                    deleted += 1
            
            logger.debug(
                "Vectors marked for deletion",
                requested=len(ids),
                deleted=deleted
            )
    
    def update(
        self,
        ids: List[str],
        embeddings: np.ndarray,
        metadata: Optional[List[Dict]] = None
    ):
        """Update existing vectors."""
        self.insert(ids, embeddings, metadata)
    
    def get_stats(self) -> Dict[str, Any]:
        """Get index statistics."""
        return {
            'total_vectors': self._index.ntotal if self._index else 0,
            'index_type': self.config.index_type,
            'embedding_dim': self.config.embedding_dim,
            'is_trained': getattr(self._index, 'is_trained', True) if self._index else False,
            'unique_items': len(self._id_map)
        }


class VectorDatabase:
    """
    Main vector database class with automatic backend selection and fallback.
    """
    
    def __init__(self, vector_config: VectorDBConfig = None):
        self.config = vector_config or config.vector_db
        self._backend: VectorDBInterface = None
        self._initialized = False
        
        logger.info(
            "Initializing vector database",
            backend_type=self.config.vector_db_type,
            embedding_dim=self.config.embedding_dim
        )
        
        self._initialize_backend()
    
    def _initialize_backend(self):
        """Initialize the appropriate backend."""
        start_time = time.perf_counter()
        
        if self.config.vector_db_type == 'milvus':
            try:
                from milvus_backend import MilvusVectorDB
                self._backend = MilvusVectorDB(self.config)
                self._initialized = True
                logger.info("Using Milvus backend")
                return
            except Exception as e:
                logger.warning(
                    "Failed to initialize Milvus, falling back to FAISS",
                    error_type=type(e).__name__,
                    error=str(e)
                )
        
        # Fallback to FAISS
        try:
            self._backend = FaissVectorDB(self.config)
            self._initialized = True
            
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.info(
                "Vector database initialized with FAISS backend",
                latency_ms=round(latency_ms, 2)
            )
        except Exception as e:
            logger.critical(
                "Failed to initialize any vector database backend",
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def index_items(
        self,
        item_ids: List[str],
        embeddings: np.ndarray,
        metadata: Optional[List[Dict]] = None
    ):
        """Index item embeddings for retrieval."""
        start_time = time.perf_counter()
        
        logger.info(
            "Indexing items",
            count=len(item_ids),
            embedding_shape=embeddings.shape
        )
        
        try:
            self._backend.insert(item_ids, embeddings, metadata)
            
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.info(
                "Items indexed successfully",
                count=len(item_ids),
                latency_ms=round(latency_ms, 2)
            )
        except Exception as e:
            logger.error(
                "Failed to index items",
                count=len(item_ids),
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def retrieve_candidates(
        self,
        user_embedding: np.ndarray,
        top_k: int = None,
        category_filter: Optional[str] = None,
        exclude_ids: Optional[List[str]] = None
    ) -> Tuple[List[str], List[float]]:
        """
        Retrieve candidate items based on user embedding similarity.
        """
        start_time = time.perf_counter()
        top_k = top_k or self.config.top_k_candidates
        exclude_ids = exclude_ids or []
        
        logger.debug(
            "Retrieving candidates",
            top_k=top_k,
            category_filter=category_filter,
            exclude_count=len(exclude_ids)
        )
        
        try:
            # Build filter expression
            filter_expr = None
            if category_filter:
                filter_expr = f"category == '{category_filter}'"
            
            # Search with extra to account for exclusions
            search_k = top_k + len(exclude_ids)
            item_ids, scores = self._backend.search(
                user_embedding,
                top_k=search_k,
                filter_expr=filter_expr
            )
            
            # Filter out excluded IDs
            if exclude_ids:
                exclude_set = set(exclude_ids)
                filtered = [
                    (iid, score) for iid, score in zip(item_ids, scores)
                    if iid not in exclude_set
                ]
                item_ids = [x[0] for x in filtered[:top_k]]
                scores = [x[1] for x in filtered[:top_k]]
            
            latency_ms = (time.perf_counter() - start_time) * 1000
            
            if len(item_ids) == 0:
                logger.warning(
                    "No candidates retrieved",
                    category_filter=category_filter,
                    exclude_count=len(exclude_ids),
                    latency_ms=round(latency_ms, 2)
                )
            else:
                logger.debug(
                    "Candidates retrieved",
                    count=len(item_ids),
                    top_score=round(scores[0], 4) if scores else 0,
                    latency_ms=round(latency_ms, 2)
                )
            
            return item_ids, scores
            
        except Exception as e:
            logger.error(
                "Failed to retrieve candidates",
                error_type=type(e).__name__,
                error=str(e)
            )
            return [], []
    
    def update_item_embedding(
        self,
        item_id: str,
        embedding: np.ndarray,
        metadata: Optional[Dict] = None
    ):
        """Update a single item's embedding."""
        self._backend.update([item_id], embedding.reshape(1, -1), [metadata] if metadata else None)
    
    def remove_items(self, item_ids: List[str]):
        """Remove items from the index."""
        logger.info(
            "Removing items from index",
            count=len(item_ids)
        )
        self._backend.delete(item_ids)
    
    def health_check(self) -> bool:
        """Check if vector database is healthy."""
        try:
            if not self._initialized:
                logger.warning("Vector database not initialized")
                return False
            
            # Try a simple search
            dummy_embedding = np.random.randn(self.config.embedding_dim).astype(np.float32)
            self._backend.search(dummy_embedding, top_k=1)
            
            logger.debug("Vector database health check passed")
            return True
            
        except Exception as e:
            logger.error(
                "Vector database health check failed",
                error_type=type(e).__name__,
                error=str(e)
            )
            return False
    
    def get_stats(self) -> Dict[str, Any]:
        """Get database statistics."""
        if hasattr(self._backend, 'get_stats'):
            return self._backend.get_stats()
        return {'initialized': self._initialized}