"""The figures a cleanup must not change.

A finance email with one amount the cleanup model got wrong reads fine and is
wrong, and nothing else would notice. The figures written as digits are the
authority; a number said in words only vouches for one written as digits on
the other side, so a verb that sounds like a number never raises an alarm.
"""

import unittest

import figures


class Changed(unittest.TestCase):
    def test_a_changed_amount_is_caught(self):
        self.assertEqual(figures.changed("birim fiyat 3,60 TL", "Birim fiyat 3,75 TL."),
                         ["3,75", "3,60"])

    def test_a_dropped_amount_is_caught(self):
        self.assertEqual(figures.changed("Fark 2.767,50 TL tutuyor, vade 60 gün",
                                         "Fark tutuyor, vade 60 gün."),
                         ["2.767,50"])

    def test_an_added_figure_is_caught(self):
        self.assertEqual(figures.changed("vade altmış gün", "Vade 90 gün."), ["90"])

    def test_figures_said_in_words_may_be_written_as_digits(self):
        self.assertEqual(figures.changed(
            "yüzde on iki buçuk ve bir milyon iki yüz elli bin lira",
            "%12,5 ve 1.250.000 TL"), [])

    def test_turkish_and_plain_separators_are_the_same_figure(self):
        self.assertEqual(figures.changed("1250000 lira", "1.250.000 lira"), [])
        self.assertEqual(figures.changed("3.75 TL", "3,75 TL"), [])
        self.assertEqual(figures.changed("3,60 TL", "3,6 TL"), [])

    def test_millions_in_words_after_digits(self):
        self.assertEqual(figures.changed("186,4 milyon TL", "186.400.000 TL"), [])
        self.assertEqual(figures.changed("186.400.000 TL", "186,4 milyon TL"), [])
        self.assertEqual(figures.changed("iki buçuk milyon", "2.500.000"), [])

    def test_a_time_said_in_words(self):
        self.assertEqual(figures.changed("saat on dört otuzda", "Saat 14.30'da."), [])
        self.assertEqual(figures.changed("saat 14:30", "saat 14.30"), [])

    def test_words_that_only_sound_like_numbers_raise_nothing(self):
        self.assertEqual(figures.changed("yemeği yedi ve bütçenin altında kaldı",
                                         "Yemeği yedi, bütçenin gerisinde kaldı."), [])

    def test_ordinals_and_suffixes(self):
        self.assertEqual(figures.changed("dördüncü çeyrek", "4. çeyrek"), [])
        self.assertEqual(figures.changed("on ikiye kadar", "12'ye kadar"), [])
        self.assertEqual(figures.changed("2027'de ödenecek", "2027'de ödenecek."), [])

    def test_percent_and_per_mille_are_not_a_hundred_or_a_thousand(self):
        self.assertEqual(figures.changed("yüzde on iki", "%12"), [])
        self.assertEqual(figures.changed("binde dokuz virgül kırk sekiz", "binde 9,48"), [])

    def test_dates_and_numbers_with_letters(self):
        self.assertEqual(figures.changed("15.11.2026 tarihli FTR-2026-004517",
                                         "15.11.2026 tarihli FTR-2026-004517"), [])
        self.assertEqual(figures.changed("15.11.2026", "15.11.2027"), ["15.11.2027", "15.11.2026"])

    def test_a_stamped_meeting_line(self):
        self.assertEqual(figures.changed("[01:05] Ben: on iki koli", "[01:05] Ben: 12 koli."), [])

    def test_a_line_s_time_stamp_is_no_figure(self):
        """A stamp is where the line goes, not something said."""
        self.assertEqual(figures.changed("[01:05] Ben: tamam\n[1:02:03] Ben: peki",
                                         "Ben: Tamam, peki."), [])

    def test_a_list_is_three_figures(self):
        self.assertEqual(figures.changed("1,2,3", "1, 2, 3"), [])

    def test_text_without_figures(self):
        self.assertEqual(figures.changed("ıı merhaba yani", "Merhaba."), [])
        self.assertEqual(figures.changed("", ""), [])


if __name__ == "__main__":
    unittest.main()
