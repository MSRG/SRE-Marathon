"""Regression tests for the site-scoped frontend Envoy configuration."""

import unittest
from pathlib import Path


class FrontendProxyConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = Path(__file__).with_name("envoy.tmpl.yaml").read_text()

    def test_unused_external_ui_clusters_and_routes_are_absent(self) -> None:
        for token in (
            "cluster: loadgen",
            "cluster: grafana",
            "cluster: jaeger",
            "- name: loadgen",
            "- name: grafana",
            "- name: jaeger",
            "${LOCUST_WEB_HOST}",
            "${GRAFANA_HOST}",
            "${JAEGER_HOST}",
            'prefix: "/loadgen/"',
            'prefix: "/grafana/"',
            'prefix: "/jaeger/"',
        ):
            self.assertNotIn(token, self.config)

    def test_site_owned_routes_and_clusters_remain(self) -> None:
        for token in (
            "cluster: frontend",
            "cluster: image-provider",
            "cluster: flagservice",
            "cluster: flagd-ui",
            "cluster_name: opentelemetry_collector_grpc",
            "cluster_name: opentelemetry_collector_http",
        ):
            self.assertIn(token, self.config)


if __name__ == "__main__":
    unittest.main()
