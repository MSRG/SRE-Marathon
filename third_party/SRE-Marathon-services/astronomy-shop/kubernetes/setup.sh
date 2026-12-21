# Kubernetes deployment setup script
# Tested on a VM with 16 physical CPUs, 16 virtual CPUs, 32GB RAM, Ubuntu 22.04
# SSH key setup
git clone git@github.com:CyanideCentral/otel-rca-playground.git astronomy-shop

sudo apt update
sudo apt upgrade -y
sudo apt install -y docker.io docker-compose-v2
sudo apt install -y golang-go
go version
go install sigs.k8s.io/kind@v0.30.0
sudo visudo
# Add /home/ubuntu/go/bin to secure_path
sudo kind create cluster
curl -LO "https://dl.k8s.io/release/$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"
sudo install -o root -g root -m 0755 kubectl /usr/local/bin/kubectl
sudo kubectl cluster-info --context kind-kind
sudo kubectl create namespace otel-demo

# Build and load images
# cd ~/astronomy-shop
sudo make build
sudo bash kubernetes/load-images.sh
# start system
sudo kubectl apply -n otel-demo -f ~/astronomy-shop/kubernetes/opentelemetry-demo.yaml

sudo kubectl --namespace otel-demo port-forward svc/frontend-proxy 8080:8080
# setup port forwarding in vscode remote: port 8080 to localhost:8080
# access http://localhost:8080

# To run Chaos Mesh, first edit config following: https://kind.sigs.k8s.io/docs/user/known-issues/#pod-errors-due-to-too-many-open-files
# edit the file /etc/sysctl.conf and add the following lines at the end of the file:
# fs.inotify.max_user_watches = 524288
# fs.inotify.max_user_instances = 512

# Then run:
curl -sSL https://mirrors.chaos-mesh.org/v2.8.0/install.sh | bash -s -- --local kind
sudo kubectl -n chaos-mesh port-forward svc/chaos-dashboard 2333:2333
# setup port forwarding in vscode remote: port 2333 to localhost:2333
# access Chaos Mesh dashboard at http://localhost:2333

# To apply changes in source code of a service, run:
# make build
# bash kubernetes/load-images.sh
# sudo kubectl -n otel-demo rollout restart deployment <service-name>

# To forward ports to access services from local machine:
sudo kubectl -n otel-demo port-forward svc/frontend-proxy 8080:8080
sudo kubectl -n otel-demo port-forward svc/prometheus 9090:9090
sudo kubectl -n otel-demo port-forward svc/jaeger-query 16686:16686
sudo kubectl -n otel-demo port-forward svc/opensearch 9200:9200

# To get file(traces.json) from pod to local machine:
POD=$(sudo kubectl -n otel-demo get pods -l app.kubernetes.io/name=opentelemetry-collector -o jsonpath='{.items[0].metadata.name}')
sudo kubectl -n otel-demo exec $POD -c debug-sidecar -- cat /otel/traces.json > ../otel-data/traces.json

sudo kubectl -n otel-demo exec -it $POD -c debug-sidecar -- sh
ls -lh ./otel/traces.json

