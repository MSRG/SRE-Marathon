# Frontend Proxy Service

This service acts as a reverse proxy for the various user-facing web interfaces.

## Modifying the Envoy Configuration

The envoy configuration is generated from the `envoy.tmpl.yaml` file in this
directory. Environment variables are substituted at deploy-time.

The proxy exposes only endpoints owned by an application site. Observability
and load-generator UIs are deployed outside those site namespaces, so they
must be reached through their own services instead of permanent STRICT_DNS
clusters in every frontend proxy.
