from pathlib import Path


def test_core_python_requirements_use_direct_injection() -> None:
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    requirements = serverless.split("  pythonRequirements:", 1)[1].split(
        "\n\nprovider:", 1
    )[0]
    package = serverless.split("package:", 1)[1].split("\n\nfunctions:", 1)[0]

    assert "zip: false" in requirements
    assert ".requirements.zip" not in package
    assert "unzip_requirements.py" not in package
