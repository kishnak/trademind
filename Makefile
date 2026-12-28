.PHONY: test demo stress
test:
	python -m unittest discover -s tests -v
demo:
	python -m intraday demo
stress:
	python -m tests.test_risk_properties
