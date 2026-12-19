import pytest

from bright_registry import elicitation

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


FORM = {
    "type": "object",
    "properties": {
        "film": {
            "type": "string",
            "title": "Which film?",
            "oneOf": [
                {"const": "1", "title": "Werwulf"},
                {"const": "2", "title": "Werewolves"},
            ],
        },
        "film_custom": {"type": "string", "title": "Which film? (other)"},
        "genres": {
            "type": "array",
            "title": "Genres",
            "items": {"anyOf": [{"const": "h", "title": "Horror"}, {"const": "d", "title": "Drama"}]},
        },
        "rewatch": {"type": "boolean", "title": "Rewatch?"},
        "stars": {"type": "integer", "title": "Stars"},
    },
}


def test_one_question_per_field_with_its_choices():
    asked = [(f.text, list(f.choices)) for f in elicitation.fields("Add a film", FORM)]
    assert asked == [
        ("Add a film\n\nWhich film?", ["Werwulf", "Werewolves"]),
        ("Genres", ["Horror", "Drama"]),
        ("Rewatch?", ["Yes", "No"]),
        ("Stars", []),
    ]


async def test_answers_become_the_form_content():
    answers = iter(["werwulf", "Horror, Comedy", "No", "4"])

    async def ask_me(text, options):
        return next(answers)

    assert await elicitation.ask("Add a film", FORM, ask_me) == {
        "film": "1",
        "genres": ["h", "Comedy"],
        "rewatch": False,
        "stars": 4,
    }


async def test_text_that_names_no_choice_goes_to_the_other_field():
    answers = iter(["Nosferatu", "", "yes", "lots"])

    async def ask_me(text, options):
        return next(answers)

    assert await elicitation.ask("Add a film", FORM, ask_me) == {
        "film_custom": "Nosferatu",
        "genres": [],
        "rewatch": True,
    }


async def test_an_unanswered_question_cancels_the_form():
    async def ask_me(text, options):
        return None

    assert await elicitation.ask("Add a film", FORM, ask_me) is None
