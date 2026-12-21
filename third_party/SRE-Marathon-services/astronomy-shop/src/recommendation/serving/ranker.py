#!/usr/bin/python
"""
Personalized Ranking Module
Applies additional business logic and re-ranking
"""

from typing import List, Tuple, Dict
import numpy as np


class PersonalizedRanker:
    """
    Applies personalized ranking on top of candidate retrieval.
    Can incorporate additional features and business rules.
    """
    
    def __init__(self):
        """Initialize ranker"""
        self.context_features = {}
    
    def rank_with_context(
        self,
        candidates: List[Tuple[str, float]],
        context: Dict = None
    ) -> List[str]:
        """
        Re-rank candidates with contextual information.
        
        Args:
            candidates: List of (product_id, score) from retrieval
            context: Additional context (time, location, device, etc.)
            
        Returns:
            Re-ranked list of product IDs
        """
        if not context:
            # No additional context, return as-is
            return [product_id for product_id, _ in candidates]
        
        # Apply business rules and re-ranking
        ranked_candidates = []
        
        for product_id, base_score in candidates:
            # Start with base score
            final_score = base_score
            
            # Apply context-based adjustments
            if context.get('boost_popular', False):
                # Boost popular items
                final_score *= 1.1
            
            if context.get('diversity', False):
                # Add diversity penalty (simplified)
                category = self._get_product_category(product_id)
                if category in [c for _, _, c in ranked_candidates]:
                    final_score *= 0.9
            
            ranked_candidates.append((product_id, final_score, self._get_product_category(product_id)))
        
        # Sort by final score
        ranked_candidates.sort(key=lambda x: x[1], reverse=True)
        
        return [product_id for product_id, _, _ in ranked_candidates]
    
    def _get_product_category(self, product_id: str) -> str:
        """Get product category (mock)"""
        # In production, fetch from feature store
        return "category_" + product_id[:2]
    
    def apply_business_rules(
        self,
        candidates: List[str],
        rules: Dict = None
    ) -> List[str]:
        """
        Apply business rules to filter/reorder candidates.
        
        Args:
            candidates: List of product IDs
            rules: Business rules to apply
            
        Returns:
            Filtered and reordered list
        """
        if not rules:
            return candidates
        
        filtered = candidates.copy()
        
        # Example: Remove out-of-stock items
        if rules.get('exclude_out_of_stock'):
            filtered = [
                pid for pid in filtered
                if not self._is_out_of_stock(pid)
            ]
        
        # Example: Promote new items
        if rules.get('promote_new_items'):
            new_items = [pid for pid in filtered if self._is_new_item(pid)]
            other_items = [pid for pid in filtered if not self._is_new_item(pid)]
            filtered = new_items + other_items
        
        return filtered
    
    def _is_out_of_stock(self, product_id: str) -> bool:
        """Check if product is out of stock (mock)"""
        # In production, check inventory service
        return False
    
    def _is_new_item(self, product_id: str) -> bool:
        """Check if product is new (mock)"""
        # In production, check product metadata
        return False