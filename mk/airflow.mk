.PHONY: lesson-10-airflow-up lesson-10-airflow-check lesson-10-airflow-down
lesson-10-airflow-up:
	@scripts/lesson10_airflow.sh up
lesson-10-airflow-check:
	@scripts/lesson10_airflow.sh check
lesson-10-airflow-down:
	@scripts/lesson10_airflow.sh down

.PHONY: lesson-10-airflow-enable
lesson-10-airflow-enable:
	@scripts/lesson10_airflow.sh enable
