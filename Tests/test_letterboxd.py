import unittest
from unittest.mock import MagicMock, patch

from Commands import letterboxd


def _mock_response(ok=True, json_data=None, text=""):
    res = MagicMock()
    res.ok = ok
    res.text = text
    if json_data is not None:
        res.json.return_value = json_data
    return res


class TestLetterboxd(unittest.TestCase):
    def test_extract_year_variants(self):
        self.assertEqual(letterboxd.extract_year("Dune 2021"), ("Dune", 2021))
        self.assertEqual(letterboxd.extract_year("Dune (1984)"), ("Dune", 1984))
        self.assertEqual(letterboxd.extract_year("The Thing [1982]"), ("The Thing", 1982))
        self.assertEqual(letterboxd.extract_year("The Matrix"), ("The Matrix", None))
        # Single-token title that is itself a year should not become empty
        self.assertEqual(letterboxd.extract_year("1917"), ("1917", None))
        # Out-of-range future year in title should be kept as part of title
        self.assertEqual(
            letterboxd.extract_year("Blade Runner 2049"), ("Blade Runner 2049", None)
        )

    @patch("Commands.letterboxd._autocomplete_films")
    def test_search_prefers_exact_title_for_year(self, mock_ac):
        mock_ac.return_value = [
            {"name": "The Strange Thing About the Johnsons", "releaseYear": 2011, "slug": "strange"},
            {"name": "The Thing", "releaseYear": 2011, "slug": "the-thing-2011"},
        ]
        hit = letterboxd._search_letterboxd("the thing", year=2011, year_from_query=True)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["slug"], "the-thing-2011")

    @patch("Commands.letterboxd._autocomplete_films")
    def test_search_falls_back_when_year_is_in_title(self, mock_ac):
        mock_ac.side_effect = [
            [{"name": "Wonder Woman", "releaseYear": 2017, "slug": "wonder-woman-2017"}],
            [{"name": "Wonder Woman 1984", "releaseYear": 2020, "slug": "wonder-woman-1984"}],
        ]
        hit = letterboxd._search_letterboxd("wonder woman", year=1984, year_from_query=True)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["slug"], "wonder-woman-1984")

    def test_parse_rating_and_top_500_rank(self):
        hist_html = (
            '<div class="rating-histogram">'
            '<a class="averagerating tooltip" '
            'title="Weighted average of 4.18 based on 3,243,174 ratings"> 4.2 </a>'
            "</div>"
        )
        stats_html = (
            '<div class="production-statistic -topFilms" '
            'aria-label="№ 390 in the Letterboxd Top 500">'
            '<span class="label">390</span></div>'
        )
        self.assertEqual(letterboxd._parse_rating_histogram(hist_html), ("4.18", "3,243,174"))
        self.assertEqual(letterboxd._parse_top_500_rank(stats_html), 390)
        self.assertEqual(letterboxd._parse_rating_histogram("   "), (None, None))
        self.assertIsNone(letterboxd._parse_top_500_rank("<div>no badge</div>"))

    def test_format_rating(self):
        film = {"name": "The Matrix", "releaseYear": 1999}
        self.assertEqual(
            letterboxd._format_rating(
                film, {"avg_rating": "4.18", "rating_count": "3,243,174", "top_rank": 390}
            ),
            "Letterboxd rating for The Matrix (1999) - 4.18/5, 3,243,174 ratings (#390 in Top 500)",
        )
        self.assertEqual(
            letterboxd._format_rating(
                {"name": "Morbius", "releaseYear": 2022},
                {"avg_rating": "1.56", "rating_count": "455,612", "top_rank": None},
            ),
            "Letterboxd rating for Morbius (2022) - 1.56/5, 455,612 ratings",
        )
        self.assertEqual(
            letterboxd._format_rating(
                {"name": "Shrek 5", "releaseYear": 2027},
                {"avg_rating": None, "rating_count": None, "top_rank": None},
            ),
            "Letterboxd rating for Shrek 5 (2027) - No average rating available.",
        )

    @patch("Commands.letterboxd.impersonated_request")
    def test_reply_with_letterboxd_end_to_end(self, mock_req):
        def fake_request(_method, url, **_kwargs):
            if "autocompletefilm" in url:
                return _mock_response(
                    json_data={
                        "data": [
                            {"name": "The Matrix", "releaseYear": 1999, "slug": "the-matrix"}
                        ]
                    }
                )
            if "rating-histogram" in url:
                return _mock_response(
                    text='<a class="averagerating" title="Weighted average of 4.18 based on 3,243,174 ratings">4.2</a>'
                )
            if "/stats/" in url:
                return _mock_response(
                    text='<div class="production-statistic -topFilms"><span class="label">390</span></div>'
                )
            return _mock_response(ok=False)

        mock_req.side_effect = fake_request

        bot = MagicMock()
        bot.state = {}
        bot.cooldown = 0
        message = {
            "command": {"botCommandParams": "The Matrix 1999", "channel": "testchan"},
            "tags": {"display-name": "Viewer"},
            "source": {"nick": "viewer"},
        }

        letterboxd.reply_with_letterboxd(bot, message)
        bot.send_privmsg.assert_called_once_with(
            "testchan",
            "Letterboxd rating for The Matrix (1999) - 4.18/5, 3,243,174 ratings (#390 in Top 500)",
        )

    def test_reply_with_letterboxd_missing_query(self):
        bot = MagicMock()
        bot.state = {}
        bot.cooldown = 0
        message = {
            "command": {"botCommandParams": "", "channel": "testchan"},
            "tags": {"display-name": "Viewer"},
            "source": {"nick": "viewer"},
        }
        letterboxd.reply_with_letterboxd(bot, message)
        bot.send_privmsg.assert_called_once_with(
            "testchan", "@Viewer, please provide a movie name."
        )


def testFilm(query: str) -> str:
    """Run a live <lb lookup for the given query and print the reply."""
    bot = MagicMock()
    bot.state = {}
    bot.cooldown = 0
    message = {
        "command": {"botCommandParams": query, "channel": "testchan"},
        "tags": {"display-name": "Viewer"},
        "source": {"nick": "viewer"},
    }
    letterboxd.reply_with_letterboxd(bot, message)
    output = bot.send_privmsg.call_args[0][1] if bot.send_privmsg.called else ""
    print(output)
    return output


if __name__ == "__main__":
    unittest.main(exit=False)
    testFilm("May 2002")
