#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""
Enhanced logging module for the recommendation service.

Provides structured logging with:
- Request/response tracing
- Performance timing
- Error context
- Component-level logging
- Correlation IDs for distributed tracing
"""






import logging
import sys
import os
import time
import uuid
import functools
import traceback
from datetime import datetime
from typing import Any, Dict, Optional, Callable
from contextvars import ContextVar
from pythonjsonlogger import jsonlogger
from opentelemetry import trace

# Original traces
class CustomJsonFormatter(jsonlogger.JsonFormatter):
    def add_fields(self, log_record, record, message_dict):
        super(CustomJsonFormatter, self).add_fields(log_record, record, message_dict)
        if not log_record.get('otelTraceID'):
            log_record['otelTraceID'] = trace.format_trace_id(trace.get_current_span().get_span_context().trace_id)
        if not log_record.get('otelSpanID'):
            log_record['otelSpanID'] = trace.format_span_id(trace.get_current_span().get_span_context().span_id)

def getJSONLogger(name):
    logger = logging.getLogger(name)
    handler = logging.StreamHandler(sys.stdout)
    formatter = CustomJsonFormatter('%(asctime)s %(levelname)s [%(name)s] [%(filename)s:%(lineno)d] [trace_id=%(otelTraceID)s span_id=%(otelSpanID)s] - %(message)s')
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger





# Context variable for request correlation
correlation_id_var: ContextVar[str] = ContextVar('correlation_id', default='')
user_id_var: ContextVar[str] = ContextVar('user_id', default='')


class CorrelatedJsonFormatter(jsonlogger.JsonFormatter):
    """JSON formatter that includes correlation ID and additional context."""
    
    def add_fields(self, log_record: Dict, record: logging.LogRecord, message_dict: Dict):
        super().add_fields(log_record, record, message_dict)
        
        # Add timestamp
        log_record['timestamp'] = datetime.utcnow().isoformat() + 'Z'
        
        # Add correlation ID
        correlation_id = correlation_id_var.get()
        if correlation_id:
            log_record['correlation_id'] = correlation_id
        
        # Add user ID if available
        user_id = user_id_var.get()
        if user_id:
            log_record['user_id'] = user_id
        
        # Add service name
        log_record['service'] = os.environ.get('OTEL_SERVICE_NAME', 'recommendation-service')
        
        # Add log level as string
        log_record['level'] = record.levelname
        
        # Add source location
        log_record['source'] = {
            'file': record.filename,
            'line': record.lineno,
            'function': record.funcName
        }


def setup_logger(name: str = 'recommendation') -> logging.Logger:
    """
    Set up a logger with JSON formatting and appropriate handlers.
    
    Args:
        name: Logger name
    
    Returns:
        Configured logger instance
    """
    logger = logging.getLogger(name)
    
    # Avoid duplicate handlers
    if logger.handlers:
        return logger
    
    # Set level from environment
    log_level = os.environ.get('LOG_LEVEL', 'INFO').upper()
    logger.setLevel(getattr(logging, log_level, logging.INFO))
    
    # Create console handler with JSON formatter
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(logging.DEBUG)
    
    # Use JSON formatting in production, readable format in development
    if os.environ.get('LOG_FORMAT', 'json').lower() == 'json':
        formatter = CorrelatedJsonFormatter(
            '%(timestamp)s %(level)s %(name)s %(message)s'
        )
    else:
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - [%(correlation_id)s] %(message)s',
            defaults={'correlation_id': 'N/A'}
        )
    
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    
    return logger


def set_correlation_id(correlation_id: Optional[str] = None) -> str:
    """Set correlation ID for the current context."""
    if correlation_id is None:
        correlation_id = str(uuid.uuid4())[:8]
    correlation_id_var.set(correlation_id)
    return correlation_id


def set_user_context(user_id: str):
    """Set user ID for the current context."""
    user_id_var.set(user_id)


def get_correlation_id() -> str:
    """Get current correlation ID."""
    return correlation_id_var.get() or 'unknown'


class LogContext:
    """Context manager for adding temporary logging context."""
    
    def __init__(self, logger: logging.Logger, **kwargs):
        self.logger = logger
        self.context = kwargs
        self.start_time = None
    
    def __enter__(self):
        self.start_time = time.perf_counter()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        elapsed_ms = (time.perf_counter() - self.start_time) * 1000
        self.context['duration_ms'] = round(elapsed_ms, 2)
        
        if exc_type is not None:
            self.context['error'] = str(exc_val)
            self.context['error_type'] = exc_type.__name__
            self.logger.error(f"Operation failed: {self.context}")
        
        return False


def log_operation(logger: logging.Logger, operation: str):
    """
    Decorator for logging function entry, exit, and errors.
    
    Usage:
        @log_operation(logger, "get_recommendations")
        def get_recommendations(user_id: str):
            ...
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            start_time = time.perf_counter()
            
            # Log entry
            logger.debug(
                f"Starting {operation}",
                extra={
                    'operation': operation,
                    'args_count': len(args),
                    'kwargs_keys': list(kwargs.keys())
                }
            )
            
            try:
                result = func(*args, **kwargs)
                
                # Log success
                elapsed_ms = (time.perf_counter() - start_time) * 1000
                logger.debug(
                    f"Completed {operation}",
                    extra={
                        'operation': operation,
                        'duration_ms': round(elapsed_ms, 2),
                        'success': True
                    }
                )
                
                return result
                
            except Exception as e:
                # Log failure with full context
                elapsed_ms = (time.perf_counter() - start_time) * 1000
                logger.error(
                    f"Failed {operation}: {str(e)}",
                    extra={
                        'operation': operation,
                        'duration_ms': round(elapsed_ms, 2),
                        'success': False,
                        'error_type': type(e).__name__,
                        'error_message': str(e),
                        'traceback': traceback.format_exc()
                    }
                )
                raise
        
        return wrapper
    return decorator


class ComponentLogger:
    """
    Logger wrapper for specific components with consistent context.
    
    Usage:
        logger = ComponentLogger('feature_store')
        logger.info("Cache hit", item_id="123", latency_ms=5.2)
    """
    
    def __init__(self, component: str, base_logger: Optional[logging.Logger] = None):
        self.component = component
        self.logger = base_logger or setup_logger(f'recommendation.{component}')
    
    def _log(self, level: int, message: str, **kwargs):
        extra = {
            'component': self.component,
            'correlation_id': get_correlation_id(),
            **kwargs
        }
        self.logger.log(level, message, extra=extra)
    
    def debug(self, message: str, **kwargs):
        self._log(logging.DEBUG, message, **kwargs)
    
    def info(self, message: str, **kwargs):
        self._log(logging.INFO, message, **kwargs)
    
    def warning(self, message: str, **kwargs):
        self._log(logging.WARNING, message, **kwargs)
    
    def error(self, message: str, **kwargs):
        if 'traceback' not in kwargs:
            kwargs['traceback'] = traceback.format_exc()
        self._log(logging.ERROR, message, **kwargs)
    
    def critical(self, message: str, **kwargs):
        if 'traceback' not in kwargs:
            kwargs['traceback'] = traceback.format_exc()
        self._log(logging.CRITICAL, message, **kwargs)
    
    def log_latency(self, operation: str, latency_ms: float, **kwargs):
        """Log operation latency with threshold-based levels."""
        kwargs['latency_ms'] = round(latency_ms, 2)
        kwargs['operation'] = operation
        
        if latency_ms > 1000:
            self.warning(f"Slow {operation}", **kwargs)
        elif latency_ms > 500:
            self.info(f"Moderate latency {operation}", **kwargs)
        else:
            self.debug(f"Completed {operation}", **kwargs)
    
    def log_error_with_context(
        self,
        message: str,
        error: Exception,
        **context
    ):
        """Log error with full context for troubleshooting."""
        self.error(
            message,
            error_type=type(error).__name__,
            error_message=str(error),
            **context
        )


class RequestLogger:
    """
    Logger for tracking recommendation requests through the pipeline.
    
    Usage:
        req_logger = RequestLogger(user_id="user_123")
        req_logger.log_stage("retrieval", candidates=100, latency_ms=25.5)
        req_logger.log_stage("ranking", candidates=10, latency_ms=15.2)
        req_logger.log_complete(recommendations=5)
    """
    
    def __init__(self, user_id: str, request_id: Optional[str] = None):
        self.user_id = user_id
        self.request_id = request_id or str(uuid.uuid4())[:8]
        self.logger = ComponentLogger('request')
        self.stages: Dict[str, Dict] = {}
        self.start_time = time.perf_counter()
        
        set_correlation_id(self.request_id)
        set_user_context(user_id)
        
        self.logger.info(
            "Request started",
            request_id=self.request_id,
            user_id=user_id
        )
    
    def log_stage(self, stage: str, **metrics):
        """Log a pipeline stage completion."""
        self.stages[stage] = {
            'timestamp': time.perf_counter() - self.start_time,
            **metrics
        }
        
        self.logger.debug(
            f"Stage completed: {stage}",
            stage=stage,
            request_id=self.request_id,
            **metrics
        )
    
    def log_complete(self, recommendations: int, source: str = 'two_tower', **extra):
        """Log request completion."""
        total_time = (time.perf_counter() - self.start_time) * 1000
        
        self.logger.info(
            "Request completed",
            request_id=self.request_id,
            user_id=self.user_id,
            recommendations_count=recommendations,
            source=source,
            total_latency_ms=round(total_time, 2),
            stages=self.stages,
            **extra
        )
    
    def log_fallback(self, reason: str, **extra):
        """Log fallback to popular items."""
        self.logger.warning(
            "Fallback triggered",
            request_id=self.request_id,
            user_id=self.user_id,
            reason=reason,
            stages_completed=list(self.stages.keys()),
            **extra
        )
    
    def log_error(self, error: Exception, stage: str, **extra):
        """Log request error."""
        total_time = (time.perf_counter() - self.start_time) * 1000
        
        self.logger.error(
            f"Request failed at stage: {stage}",
            request_id=self.request_id,
            user_id=self.user_id,
            stage=stage,
            error_type=type(error).__name__,
            error_message=str(error),
            total_latency_ms=round(total_time, 2),
            stages_completed=list(self.stages.keys()),
            **extra
        )


# Pre-configured component loggers
model_logger = ComponentLogger('model')
feature_store_logger = ComponentLogger('feature_store')
vector_db_logger = ComponentLogger('vector_db')
ranking_logger = ComponentLogger('ranking')
data_collector_logger = ComponentLogger('data_collector')
server_logger = ComponentLogger('server')