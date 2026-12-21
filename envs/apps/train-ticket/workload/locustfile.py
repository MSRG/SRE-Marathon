"""Train Ticket's workload driver: the journeys the probes read, at a steady low rate.

Runs inside the cluster against the dashboard (`ts-ui-dashboard:8080`), which proxies `/api/v1/`
to the gateway. Every request here is one the harness's probes also make, so the load generator
and the probes agree on what "healthy" means. Nothing under the admin basic-info prefix: the
gateway's Sentinel rule blocks it above 20 requests per second, and a block response would look
like a fault. The search date is static and far in the future because a past date
answers an empty list, which a probe reads as red.
"""

import uuid

from locust import HttpUser, between, task

LOGIN = {"username": "fdse_microservice", "password": "111111"}
SEARCH = {"startPlace": "Shang Hai", "endPlace": "Su Zhou", "departureTime": "2030-01-01 00:00:00"}
LISTS = (
    "/api/v1/stationservice/stations",
    "/api/v1/travelservice/trips",
    "/api/v1/trainservice/trains",
    "/api/v1/routeservice/routes",
    "/api/v1/configservice/configs",
    "/api/v1/priceservice/prices",
)


class Traveller(HttpUser):
    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.headers = {}
        self.user_id = None
        self.login()

    def login(self) -> None:
        with self.client.post("/api/v1/users/login", json=LOGIN, name="login", catch_response=True) as response:
            data = response.json().get("data") if response.ok else None
            if not data:
                response.failure("no token")
                return
            self.headers = {"Authorization": f"Bearer {data['token']}"}
            self.user_id = data["userId"]

    @task(6)
    def lists(self) -> None:
        for path in LISTS:
            self.client.get(path, name=path)

    @task(3)
    def search(self) -> None:
        self.client.post("/api/v1/travelservice/trips/left", json=SEARCH, name="search")

    @task(1)
    def contact(self) -> None:
        if not self.user_id:
            self.login()
            return
        contact = {
            "name": f"marathon-{uuid.uuid4().hex[:8]}",
            "accountId": self.user_id,
            "documentType": 1,
            "documentNumber": "0",
            "phoneNumber": "0",
        }
        with self.client.post(
            "/api/v1/contactservice/contacts",
            json=contact,
            headers=self.headers,
            name="contact create",
            catch_response=True,
        ) as response:
            created = response.json().get("data") if response.ok else None
            if not created:
                response.failure("no contact")
                return
        self.client.delete(
            f"/api/v1/contactservice/contacts/{created['id']}", headers=self.headers, name="contact delete"
        )
