.PHONY: install lint test eval web demo docker-build docker-run deploy-cloud-run deploy-agent-engine

install:
	python3 -m pip install --upgrade pip
	python3 -m pip install -e ".[dev,eval]"

lint:
	ruff check .

test:
	pytest -v

eval:
	adk eval acmeops acmeops/incident_triage.evalset.json --config_file_path acmeops/test_config.json

web:
	adk web .

demo:
	python3 run_demo.py

docker-build:
	docker build -t acmeops-agent:local .

docker-run:
	docker run --rm -p 8080:8080 --env-file .env acmeops-agent:local

deploy-cloud-run:
	@test -n "$(GCP_PROJECT)" || (echo "Set GCP_PROJECT=<your-project-id>" && exit 1)
	adk deploy cloud_run \
		--project "$(GCP_PROJECT)" \
		--region "$${GCP_REGION:-us-central1}" \
		--service_name acmeops-agent \
		--app_name acmeops \
		--with_ui \
		acmeops

deploy-agent-engine:
	@test -n "$(GCP_PROJECT)" || (echo "Set GCP_PROJECT=<your-project-id>" && exit 1)
	@test -n "$(STAGING_BUCKET)" || (echo "Set STAGING_BUCKET=gs://<your-bucket>" && exit 1)
	adk deploy agent_engine \
		--project "$(GCP_PROJECT)" \
		--region "$${GCP_REGION:-us-central1}" \
		--display_name "AcmeOps Incident Triage Agent" \
		--staging_bucket "$(STAGING_BUCKET)" \
		--otel_to_cloud \
		acmeops
