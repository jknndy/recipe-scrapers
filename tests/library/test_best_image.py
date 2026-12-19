import unittest

from recipe_scrapers import scrape_html
from recipe_scrapers._factory import SchemaScraperFactory
from recipe_scrapers.plugins.best_image import BestImagePlugin


def recipe_page(schema_image, extra_head=""):
    return f"""
<html>
<head>
{extra_head}
<script type="application/ld+json">
{{
  "@context": "https://schema.org",
  "@type": "Recipe",
  "name": "Best Image Test",
  "image": {schema_image},
  "recipeIngredient": [],
  "recipeInstructions": []
}}
</script>
</head>
</html>
"""


class TestBestImageSelection(unittest.TestCase):
    def scrape(self, html, url="https://recipe.test/best-image", **kwargs):
        return SchemaScraperFactory.generate(html=html, url=url, **kwargs)

    def test_one_known_dimension_is_not_scored_as_a_square(self):
        html = recipe_page(
            '"https://images.example.com/recipe-800x800.jpg"',
            '<meta property="og:image" content="https://images.example.com/wide.jpg">'
            '<meta property="og:image:width" content="1800">',
        )
        scraper = self.scrape(html)
        self.assertEqual(
            "https://images.example.com/recipe-800x800.jpg",
            scraper.image(),
        )

    def test_url_transforms_use_delivered_size_and_ignore_focal_points(self):
        cases = {
            "https://cdn.example.com/w_2880%2Ch_1620/photo.jpg": (2880, 1620),
            "https://cdn.example.com/photo.jpg?wid=1200": (1200, None),
            "https://cdn.example.com/photo.jpg?fit=1200%2C628": (1200, 628),
            "https://cdn.example.com/photo.jpg?resize=500,500": (500, 500),
            "https://cdn.example.com/photo.jpg?rule=w2000_auto": (2000, None),
            "https://cdn.example.com/photo.jpg?format=1500w": (1500, None),
            "https://cdn.example.com/16x9/1920@80.jpg": (1920, None),
            "https://cdn.example.com/photo-3600x2400.jpg?w=1200&h=630": (1200, 630),
            "https://cdn.example.com/cake-80x80.jpg": (80, 80),
            "https://cdn.example.com/1500x0/filters:focal(2330x1510:2332x1512)/photo.jpg": (
                1500,
                None,
            ),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                candidate = {"url": url, "width": None, "height": None}
                self.assertEqual(
                    expected, BestImagePlugin._ensure_dimensions(candidate)
                )

        focal_only = {
            "url": "https://cdn.example.com/filters:focal(2330x1510:2332x1512)/photo.jpg",
            "width": None,
            "height": None,
        }
        self.assertEqual(
            (None, None),
            BestImagePlugin._ensure_dimensions(focal_only),
        )

    def test_delivered_transform_beats_filename_and_focal_coordinates(self):
        html = recipe_page(
            '"https://images.example.com/photo-3600x2400.jpg?w=1200&h=630"',
            '<meta name="twitter:image" content="https://images.example.com/photo-3600x2400.jpg?w=1024&h=512">'
            '<meta property="og:image" content="https://images.example.com/thmb/1500x0/filters:focal(2330x1510:2332x1512)/crop.jpg">'
            '<meta property="og:image:width" content="1500">'
            '<meta property="og:image:height" content="1001">',
        )
        scraper = self.scrape(html)
        self.assertEqual(
            "https://images.example.com/thmb/1500x0/filters:focal(2330x1510:2332x1512)/crop.jpg",
            scraper.image(),
        )

    def test_unsized_original_beats_smaller_derivative_of_the_same_file(self):
        html = recipe_page(
            "["
            '"https://images.example.com/uploads/IMG_0771.jpg",'
            '"https://images.example.com/uploads/IMG_0771-500x500.jpg"'
            "]"
        )
        scraper = self.scrape(html)
        self.assertEqual(
            "https://images.example.com/uploads/IMG_0771.jpg",
            scraper.image(),
        )

    def test_larger_same_file_transform_beats_smaller_sized_copy(self):
        html = recipe_page(
            '"https://cdn.example.com/photo.jpg?rule=w2000_auto"',
            '<meta property="og:image" content="https://cdn.example.com/photo.jpg?rule=w1600_auto">'
            '<meta property="og:image:width" content="1600">'
            '<meta property="og:image:height" content="1200">',
        )
        scraper = self.scrape(html)
        self.assertEqual(
            "https://cdn.example.com/photo.jpg?rule=w2000_auto",
            scraper.image(),
        )

    def test_http_and_https_copies_merge_and_return_https(self):
        html = recipe_page(
            '"https://images.example.com/photo.jpg"',
            '<meta property="og:image" content="http://images.example.com/photo.jpg">'
            '<meta property="og:image:width" content="1460">'
            '<meta property="og:image:height" content="2190">',
        )
        scraper = self.scrape(html)
        self.assertEqual("https://images.example.com/photo.jpg", scraper.image())

    def test_opengraph_size_tags_stay_with_the_opengraph_image(self):
        html = recipe_page(
            '"https://images.example.com/schema-500x500.jpg"',
            '<meta property="og:image" content="https://images.example.com/og.jpg">'
            '<meta name="twitter:image" content="https://images.example.com/twitter.jpg">'
            '<meta property="og:image:width" content="1600">'
            '<meta property="og:image:height" content="900">',
        )
        scraper = self.scrape(html)
        self.assertEqual("https://images.example.com/og.jpg", scraper.image())

    def test_size_tags_before_the_image_url_are_kept(self):
        html = recipe_page(
            '"https://images.example.com/schema-500x500.jpg"',
            '<meta property="og:image:width" content="1400">'
            '<meta property="og:image:height" content="900">'
            '<meta property="og:image" content="https://images.example.com/og.jpg">',
        )
        scraper = self.scrape(html)
        self.assertEqual("https://images.example.com/og.jpg", scraper.image())

    def test_twitter_size_tags_are_read(self):
        html = recipe_page(
            '"https://images.example.com/schema-500x500.jpg"',
            '<meta name="twitter:image" content="https://images.example.com/twitter.jpg">'
            '<meta name="twitter:image:width" content="1200">'
            '<meta name="twitter:image:height" content="800">',
        )
        scraper = self.scrape(html)
        self.assertEqual("https://images.example.com/twitter.jpg", scraper.image())

    def test_schemeless_page_url_resolves_relative_images_as_https(self):
        html = recipe_page('"/images/recipe.jpg"')
        scraper = self.scrape(html, url="recipe.test")
        self.assertEqual("https://recipe.test/images/recipe.jpg", scraper.image())

    def test_simple_opengraph_fallback_honors_best_image_false(self):
        html = """
<html>
<head>
<meta property="og:title" content="OpenGraph Recipe">
<meta property="og:image" content="https://img.example.com/og-800x600.jpg">
<meta property="og:image" content="https://img.example.com/og-1200x800.jpg">
<meta name="twitter:image" content="https://img.example.com/tw-2000x2000.jpg">
</head>
</html>
"""
        selected = scrape_html(
            html,
            "https://example.org/recipe",
            supported_only=False,
            simple_opengraph=True,
        )
        first = scrape_html(
            html,
            "https://example.org/recipe",
            supported_only=False,
            simple_opengraph=True,
            best_image=False,
        )
        self.assertEqual("https://img.example.com/tw-2000x2000.jpg", selected.image())
        self.assertEqual("https://img.example.com/og-800x600.jpg", first.image())

    def test_schema_url_lists_and_content_url_are_candidates(self):
        list_html = recipe_page(
            '{"@type": "ImageObject", "url": ['
            '"https://images.example.com/one.jpg",'
            '"https://images.example.com/two-1600x900.jpg"'
            "]}"
        )
        content_html = recipe_page(
            '{"@type": "ImageObject", "contentUrl": "https://images.example.com/c-1600x900.jpg"}'
        )
        thumbnail_html = recipe_page(
            '{"@type": "ImageObject",'
            '"url": "https://images.example.com/full.jpg",'
            '"thumbnailUrl": "https://images.example.com/thumb-2000x2000.jpg"}'
        )
        self.assertEqual(
            "https://images.example.com/two-1600x900.jpg",
            self.scrape(list_html).image(),
        )
        self.assertEqual(
            "https://images.example.com/c-1600x900.jpg",
            self.scrape(content_html).image(),
        )
        self.assertEqual(
            "https://images.example.com/full.jpg",
            self.scrape(thumbnail_html).image(),
        )

    def test_junk_matching_keeps_recipe_filenames_and_inner_image(self):
        recipe_icon = recipe_page(
            "["
            '"https://images.example.com/photos/recipe-icon-dish.jpg",'
            '"https://images.example.com/photos/small-thumb.jpg"'
            "]"
        )
        all_junk = recipe_page(
            '["https://images.example.com/logo.png", "https://images.example.com/favicon.ico"]'
        )
        site_icon = recipe_page(
            "["
            '"https://images.example.com/recipe.jpg",'
            '"https://images.example.com/cropped-Site-Icon.png"'
            "]"
        )
        self.assertEqual(
            "https://images.example.com/photos/recipe-icon-dish.jpg",
            self.scrape(recipe_icon).image(),
        )
        self.assertEqual(
            "https://images.example.com/logo.png",
            self.scrape(all_junk).image(),
        )
        self.assertEqual(
            "https://images.example.com/recipe.jpg",
            self.scrape(site_icon).image(),
        )
        self.assertFalse(
            BestImagePlugin._is_junk_url(
                "https://images.example.com/blog/logo/hero-cake.jpg"
            )
        )
        self.assertTrue(
            BestImagePlugin._is_junk_url("https://images.example.com/media/icon.jpg")
        )


class TestBestImageHelpers(unittest.TestCase):
    def test_blank_and_thumbnail_schema_entries(self):
        self.assertEqual([], list(BestImagePlugin._normalize_entries("   ")))
        self.assertEqual(
            [
                {
                    "url": "https://images.example.com/thumb.jpg",
                    "width": None,
                    "height": None,
                }
            ],
            list(
                BestImagePlugin._normalize_entries(
                    {
                        "thumbnailUrl": [
                            None,
                            "  ",
                            "https://images.example.com/thumb.jpg",
                            "https://images.example.com/thumb.jpg",
                        ]
                    }
                )
            ),
        )
        self.assertEqual(
            ["https://images.example.com/thumb-one.jpg"],
            [
                item["url"]
                for item in BestImagePlugin._normalize_entries(
                    {"thumbnailUrl": "https://images.example.com/thumb-one.jpg"}
                )
            ],
        )

    def test_twitter_size_tags_before_the_image_url_are_kept(self):
        html = recipe_page(
            '"https://images.example.com/schema-400x400.jpg"',
            '<meta name="twitter:image:width" content="1200">'
            '<meta name="twitter:image:height" content="800">'
            '<meta name="twitter:image" content="https://images.example.com/twitter.jpg">',
        )
        scraper = SchemaScraperFactory.generate(
            html=html, url="https://recipe.test/best-image"
        )
        self.assertEqual("https://images.example.com/twitter.jpg", scraper.image())

    def test_meta_collection_skips_a_scraper_without_soup(self):
        candidates = {}
        BestImagePlugin._collect_meta_image_candidates(object(), candidates, "")
        self.assertEqual({}, candidates)

    def test_url_and_dimension_edge_cases(self):
        self.assertIsNone(BestImagePlugin._merge_candidate({}, None, "schema"))
        self.assertEqual("", BestImagePlugin._resolve_base_url(""))
        self.assertEqual(
            "https://cdn.example.com/photo.jpg",
            BestImagePlugin._resolve_base_url("//cdn.example.com/photo.jpg"),
        )
        self.assertIsNone(BestImagePlugin._normalize_url(None))
        self.assertIsNone(BestImagePlugin._normalize_url("mailto:cook@example.com"))
        self.assertEqual(0, BestImagePlugin._source_priority(set()))
        self.assertIsNone(BestImagePlugin._parse_dimension("wide"))
        self.assertEqual(1200, BestImagePlugin._parse_dimension({"maxValue": "1200px"}))
        self.assertIsNone(BestImagePlugin._parse_dimension({"unit": "px"}))
        self.assertIsNone(BestImagePlugin._parse_dimension(["1200"]))
        self.assertEqual(
            (None, None), BestImagePlugin._extract_transform_dimensions("")
        )
        self.assertIsNone(BestImagePlugin._extract_filename_dimensions(""))
        self.assertIsNone(
            BestImagePlugin._extract_filename_dimensions(
                "https://cdn.example.com/photo-20x20.jpg"
            )
        )
        self.assertIsNone(
            BestImagePlugin._extract_filename_dimensions(
                "https://cdn.example.com/1500x00/photo.jpg"
            )
        )
        self.assertEqual("", BestImagePlugin._image_identity(""))
        self.assertEqual(
            (1200, 630),
            BestImagePlugin._extract_dimensions_from_url(
                "https://cdn.example.com/photo.jpg?w=1200&h=630"
            ),
        )
        self.assertEqual(
            (800, 600),
            BestImagePlugin._extract_dimensions_from_url(
                "https://cdn.example.com/photo-800x600.jpg"
            ),
        )
        self.assertIsNone(
            BestImagePlugin._extract_dimensions_from_url(
                "https://cdn.example.com/photo.jpg"
            )
        )
        candidate = {
            "url": "https://cdn.example.com/photo-800x600.jpg",
            "width": 800,
            "height": None,
        }
        self.assertEqual((800, 600), BestImagePlugin._ensure_dimensions(candidate))

    def test_selection_tiebreaks_and_legacy_score(self):
        self.assertEqual(
            0,
            BestImagePlugin._compare_rank_size(
                {"rank_width": 800, "rank_height": 800},
                {"rank_width": 800, "rank_height": 800},
            ),
        )
        self.assertEqual(
            -1,
            BestImagePlugin._compare_rank_size(
                {"rank_width": None, "rank_height": None},
                {"rank_width": 900, "rank_height": 600},
            ),
        )
        self.assertEqual(
            1,
            BestImagePlugin._compare_known_size(
                {"width": None, "height": 900},
                {"width": None, "height": 600},
            ),
        )
        self.assertTrue(
            BestImagePlugin._is_better_tiebreak(
                {
                    "url": "https://images.example.com/photo.jpg",
                    "sources": {"schema"},
                    "order": 1,
                },
                {
                    "url": "http://images.example.com/photo.jpg",
                    "sources": {"schema"},
                    "order": 0,
                },
            )
        )
        self.assertTrue(
            BestImagePlugin._is_better_tiebreak(
                {
                    "url": "https://images.example.com/photo.jpg",
                    "sources": {"schema"},
                    "order": 1,
                },
                {
                    "url": "https://images.example.com/photo.jpg?a=1?b=2",
                    "sources": {"schema"},
                    "order": 0,
                },
            )
        )
        self.assertTrue(
            BestImagePlugin._url_has_size_transform(
                "https://images.example.com/photo.jpg?w=1200"
            )
        )
        self.assertTrue(
            BestImagePlugin._url_has_size_transform(
                "https://images.example.com/photo-500x500.jpg"
            )
        )
        self.assertTrue(
            BestImagePlugin._url_has_size_transform(
                "https://media.example.com/tip/lg/photo.jpg"
            )
        )
        self.assertEqual(
            (-1, 0, 0, 2),
            BestImagePlugin._score_candidate(
                {"url": "https://images.example.com/logo.png", "order": 2}
            ),
        )
        self.assertEqual(
            (480000, 2, 1, -1),
            BestImagePlugin._score_candidate(
                {
                    "url": "https://images.example.com/photo-800x600.jpg",
                    "sources": {"schema"},
                    "order": 1,
                }
            ),
        )
