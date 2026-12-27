"""Deterministic publication responses shared by picker tests and measurements."""


def recording(book: int, number: int, count: int) -> dict:
    return {
        "booknum": book,
        "track": number,
        "duration": count * 5 + 2,
        "file": {
            "url": f"https://example.jw.org/{book}/{number}.mp3",
            "checksum": f"{book * 1000 + number:032x}",
        },
        "markers": {
            "markers": [
                {
                    "verseNumber": i + 1,
                    "startTime": f"00:{(i * 5 + 2) // 60:02}:{(i * 5 + 2) % 60:02}.000",
                    "duration": "00:00:05.000",
                }
                for i in range(count)
            ]
        },
    }


def catalog_reply(params: dict, *, books: int = 2, chapters: int = 3, verses: int = 24) -> dict:
    language = params["langwritten"]
    book = params["booknum"]
    if params["fileformat"] != "MP3":
        raise AssertionError("Unexpected publication format")
    if book:
        items = [recording(book, n, verses) for n in range(1, chapters + 1)]
    else:
        items = [{"booknum": n, "title": f"{language} {n}"} for n in range(1, books + 1)]
    return {"pub": "nwt", "booknum": book, "fileformat": ["MP3"], "files": {language: {"MP3": items}}}
