"""
Mock product catalog service for local testing.
"""
import grpc
from concurrent import futures
import sys
import logging

# Import your protobuf files
import demo_pb2
import demo_pb2_grpc

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('mock_catalog')


class MockProductCatalogService(demo_pb2_grpc.ProductCatalogServiceServicer):
    """Mock implementation of ProductCatalogService."""
    
    def __init__(self):
        # Generate mock products
        self.products = []
        for i in range(100):
            product = demo_pb2.Product()
            product.id = f"ITEM_{i:06d}"
            product.name = f"Product {i}"
            product.description = f"Description for product {i}"
            product.picture = f"/static/img/products/product_{i}.jpg"
            
            # Set price
            money = demo_pb2.Money()
            money.currency_code = "USD"
            money.units = 10 + (i % 100)
            money.nanos = 0
            product.price_usd.CopyFrom(money)
            
            product.categories.extend([f"category_{i % 10}"])
            
            self.products.append(product)
        
        logger.info(f"Mock catalog initialized with {len(self.products)} products")
    
    def ListProducts(self, request, context):
        """Return all products."""
        logger.info("ListProducts called")
        response = demo_pb2.ListProductsResponse()
        response.products.extend(self.products)
        return response
    
    def GetProduct(self, request, context):
        """Return specific product."""
        logger.info(f"GetProduct called for id: {request.id}")
        # Find product by ID
        for product in self.products:
            if product.id == request.id:
                return product
        
        # If not found, return first product
        if self.products:
            return self.products[0]
        
        context.set_code(grpc.StatusCode.NOT_FOUND)
        context.set_details('Product not found')
        return demo_pb2.Product()
    
    def SearchProducts(self, request, context):
        """Search products by query."""
        logger.info(f"SearchProducts called with query: {request.query}")
        response = demo_pb2.SearchProductsResponse()
        # Return all products for simplicity
        response.results.extend(self.products)
        return response


def serve():
    """Start the mock catalog service."""
    port = '3550'
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    demo_pb2_grpc.add_ProductCatalogServiceServicer_to_server(
        MockProductCatalogService(), server
    )
    server.add_insecure_port(f'[::]:{port}')
    server.start()
    logger.info(f'Mock Product Catalog Service started on port {port}')
    
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        logger.info('Shutting down mock catalog service')
        server.stop(0)


if __name__ == '__main__':
    serve()