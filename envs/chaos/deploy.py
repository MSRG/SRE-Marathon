import subprocess
from pathlib import Path

from sregym.service.helm import Helm
from sregym.service.kubectl import KubeCtl

PROFILE_DIR = Path(__file__).resolve().parent
NAMESPACE = "fault-control"
CHART_VERSION = "2.8.3"
REPOSITORY = "https://charts.chaos-mesh.org"


def deploy() -> None:
    Helm.add_repo("chaos-mesh", REPOSITORY)
    Helm.repo_update()
    version = subprocess.check_output(["helm", "version", "--template", "{{.Version}}"], text=True).strip()
    rollback = "--rollback-on-failure" if int(version.removeprefix("v").split(".", 1)[0]) >= 4 else "--atomic"
    subprocess.run(
        [
            "helm",
            "upgrade",
            "--install",
            "chaos-mesh",
            "chaos-mesh/chaos-mesh",
            "--namespace",
            NAMESPACE,
            "--create-namespace",
            "--version",
            CHART_VERSION,
            "--values",
            str(PROFILE_DIR / "values.yaml"),
            rollback,
            "--wait",
            "--timeout",
            "10m",
        ],
        check=True,
    )
    KubeCtl().wait_for_ready(NAMESPACE)


if __name__ == "__main__":
    deploy()
