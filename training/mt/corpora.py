"""Where each registered corpus is fetched from and how its archive is laid out.

Sizes and SHA-256 digests were read from the sources' own servers on 2026-12-22. A file that does
not match its digest is never used.
"""

from __future__ import annotations

from dataclasses import dataclass

from training.mt.common import MtError

UN_FILES = "https://www.un.org/dgacm/sites/www.un.org.dgacm/files/files/UNCORPUS"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36"
)


@dataclass(frozen=True)
class Download:
    url: str
    sha256: str
    size: int

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Texts:
    """A parallel text: the archive parts it arrives in and the member holding each language.

    The parts are chunks of one ``tar.gz`` stream, concatenated in order before extraction.
    """

    downloads: tuple[Download, ...]
    members: dict[str, str]

    def member(self, language: str) -> str:
        try:
            return self.members[language]
        except KeyError:
            raise MtError(f"this text has no member for language {language!r}") from None


CORPORA: dict[str, Texts] = {
    "un-parallel-corpus": Texts(
        downloads=(
            Download(
                f"{UN_FILES}/UNv1.0.en-es.tar.gz.00",
                "a7560a7a4e28995ce3408ab0f4709411370ce5d3c8a5a332fe0871811b65ed90",
                1073741824,
            ),
            Download(
                f"{UN_FILES}/UNv1.0.en-es.tar.gz.01",
                "8f841616beec53d23661c89f2d7ebadadd4ea9567c68167ed3014c3c94d4f51b",
                1016695905,
            ),
        ),
        members={
            "en": "en-es/UNv1.0.en-es.en",
            "es": "en-es/UNv1.0.en-es.es",
            "ids": "en-es/UNv1.0.en-es.ids",
        },
    ),
    "europarl": Texts(
        downloads=(
            Download(
                "https://www.statmt.org/europarl/v7/es-en.tgz",
                "a545b5be4dc7593aab4db7b07dc9be2a381c31aca5a9a77cf18ff77c4370c473",
                195067649,
            ),
        ),
        members={"en": "europarl-v7.es-en.en", "es": "europarl-v7.es-en.es"},
    ),
}

TEST_SETS: dict[str, dict] = {
    "un-test": {
        "source": "un-parallel-corpus",
        "name": "UN Parallel Corpus v1.0 test set",
        "texts": Texts(
            downloads=(
                Download(
                    f"{UN_FILES}/UNv1.0.testsets.tar.gz",
                    "0b4040d723eab132fadc7809a329a4787b338a424ef23bfe3e029d41b7e0153d",
                    3620708,
                ),
            ),
            members={
                "en": "testsets/testset/UNv1.0.testset.en",
                "es": "testsets/testset/UNv1.0.testset.es",
                "ids": "testsets/testset/UNv1.0.testset.ids",
            },
        ),
    }
}
