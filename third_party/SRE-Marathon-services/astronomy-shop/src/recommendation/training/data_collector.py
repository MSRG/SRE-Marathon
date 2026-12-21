#!/usr/bin/python
"""
Online Data Collection for Training
Collects user-item interactions for model training
"""

import csv
import os
from datetime import datetime
from typing import Dict, List
import json


class InteractionCollector:
    """
    Collects user-item interaction data for training.
    In production, this would write to a data warehouse.
    """
    
    def __init__(self, output_dir: str = "./data/interactions"):
        """
        Initialize interaction collector.
        
        Args:
            output_dir: Directory to store interaction data
        """
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)
        
        self.current_file = self._get_current_file()
        self.buffer = []
        self.buffer_size = 100
    
    def _get_current_file(self) -> str:
        """Get current data file path"""
        date_str = datetime.now().strftime("%Y%m%d")
        return os.path.join(self.output_dir, f"interactions_{date_str}.csv")
    
    def log_interaction(
        self,
        user_id: str,
        item_id: str,
        interaction_type: str,
        context: Dict = None
    ):
        """
        Log a user-item interaction.
        
        Args:
            user_id: User identifier
            item_id: Item identifier
            interaction_type: Type of interaction (view, click, purchase, etc.)
            context: Additional context
        """
        interaction = {
            'timestamp': datetime.now().isoformat(),
            'user_id': user_id,
            'item_id': item_id,
            'interaction_type': interaction_type,
            'context': json.dumps(context) if context else '{}'
        }
        
        self.buffer.append(interaction)
        
        if len(self.buffer) >= self.buffer_size:
            self._flush_buffer()
    
    def _flush_buffer(self):
        """Write buffer to disk"""
        if not self.buffer:
            return
        
        file_exists = os.path.exists(self.current_file)
        
        with open(self.current_file, 'a', newline='') as f:
            fieldnames = ['timestamp', 'user_id', 'item_id', 'interaction_type', 'context']
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            
            if not file_exists:
                writer.writeheader()
            
            writer.writerows(self.buffer)
        
        self.buffer.clear()
    
    def close(self):
        """Flush remaining data and close"""
        self._flush_buffer()