from hashlib import sha256
from pathlib import Path
from shutil import copyfileobj
from urllib.request import urlopen

from services import ArgosTranslation, ServiceError, verified_tls_context


MODEL_SHA256 = "9960466e7c3ea1732ef8a2260e8f25581498e9b4c3319b442ee1ea8ba0264466"
MODEL_MIRROR = (
    "https://huggingface.co/TiberiuCristianLeon/Argostranslate/resolve/"
    "27385bdc9b123912253cdd2f6e2b1c4b02dc19f3/translate-en_fa-1_5.argosmodel"
)


def verify_model(archive):
    digest = sha256()
    with archive.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != MODEL_SHA256:
        raise ValueError(f"Incorrect SHA-256 for {archive.name}")


def download_model(archive):
    temporary = archive.with_suffix(".setup-part")
    context = verified_tls_context()
    for url in (ArgosTranslation.URL, MODEL_MIRROR):
        try:
            with urlopen(url, timeout=15, context=context) as source, temporary.open("wb") as target:
                copyfileobj(source, target)
            verify_model(temporary)
        except (OSError, ValueError):
            continue
        temporary.replace(archive)
        return
    raise ServiceError("Argos model download")


def main():
    local = ArgosTranslation(Path(__file__).with_name(".translation"))
    local.configure()
    from argostranslate import package

    installed = any(model.from_code == "en" and model.to_code == "fa" for model in package.get_installed_packages())
    if not installed:
        archive = local.data_dir / "en-fa.argosmodel"
        if not archive.is_file():
            download_model(archive)
        verify_model(archive)
        package.install_from_path(archive)
    if not local.translate(["Hello, how are you?"])[0]:
        raise ServiceError("Argos Translate")
    print("English-to-Persian offline translation is ready.")


if __name__ == "__main__":
    main()
