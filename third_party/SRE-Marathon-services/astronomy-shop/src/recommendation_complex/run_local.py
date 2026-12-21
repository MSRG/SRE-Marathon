"""
Local test runner for the recommendation service.
"""
import os
import sys
import time
import subprocess
import signal
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('test_runner')


class ServiceRunner:
    """Manages running services for local testing."""
    
    def __init__(self):
        self.processes = []
    
    def start_service(self, name, script, port):
        """Start a service in a subprocess."""
        logger.info(f"Starting {name} on port {port}...")
        
        # Set environment variables
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        
        process = subprocess.Popen(
            [sys.executable, script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True
        )
        
        self.processes.append((name, process))
        logger.info(f"{name} started with PID {process.pid}")
        
        return process
    
    def wait_for_service(self, port, timeout=10):
        """Wait for a service to be ready."""
        import socket
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                result = sock.connect_ex(('localhost', port))
                sock.close()
                
                if result == 0:
                    logger.info(f"Service on port {port} is ready")
                    return True
            except Exception:
                pass
            
            time.sleep(0.5)
        
        logger.warning(f"Service on port {port} not ready after {timeout}s")
        return False
    
    def stop_all(self):
        """Stop all services."""
        logger.info("Stopping all services...")
        
        for name, process in self.processes:
            logger.info(f"Stopping {name}...")
            process.terminate()
            
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning(f"{name} did not terminate gracefully, killing...")
                process.kill()
        
        logger.info("All services stopped")


def load_env_file(filepath='.env.local'):
    """Load environment variables from file."""
    if not Path(filepath).exists():
        logger.warning(f"Environment file {filepath} not found")
        return
    
    with open(filepath) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                key, value = line.split('=', 1)
                os.environ[key] = value
    
    logger.info(f"Loaded environment from {filepath}")


def main():
    """Run all services for local testing."""
    # Load environment
    load_env_file()
    
    runner = ServiceRunner()
    
    try:
        # Start mock product catalog
        catalog_process = runner.start_service(
            'Product Catalog',
            'mock_product_catalog.py',
            3550
        )
        
        # Wait for catalog to be ready
        runner.wait_for_service(3550)
        
        # Patch OpenFeature
        from mock_flagd import patch_openfeature
        patch_openfeature()
        
        # Start recommendation service
        rec_process = runner.start_service(
            'Recommendation Service',
            'recommendation_server.py',
            8080
        )
        
        # Wait for recommendation service to be ready
        runner.wait_for_service(8080)
        
        logger.info("\n" + "="*60)
        logger.info("All services started successfully!")
        logger.info("="*60)
        logger.info("\nServices running:")
        logger.info("  - Product Catalog: localhost:3550")
        logger.info("  - Recommendation Service: localhost:8080")
        logger.info("\nPress Ctrl+C to stop all services\n")
        logger.info("="*60 + "\n")
        
        # Monitor processes
        while True:
            time.sleep(1)
            
            # Check if any process died
            for name, process in runner.processes:
                if process.poll() is not None:
                    logger.error(f"{name} died unexpectedly!")
                    return
    
    except KeyboardInterrupt:
        logger.info("\nReceived interrupt signal")
    
    finally:
        runner.stop_all()


if __name__ == '__main__':
    main()