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
        self.assertEqual(figures.changed("vade 60 gün", "Vade 60 gün, 90 gün."), ["90"])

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

    def test_a_speaker_s_number_is_no_figure(self):
        """A label such as "Karşı taraf 2" names a voice; its 2 must neither vouch nor count."""
        self.assertEqual(figures.changed("[00:10] Karşı taraf 2: fiyat 2 lira",
                                         "[00:10] Karşı taraf 2: Fiyat lira."), ["2"])
        self.assertEqual(figures.changed("[00:10] Karşı taraf 2: tamam\n[00:12] Speaker 3: peki",
                                         "[00:10] Ayşe: Tamam.\n[00:12] Ali: Peki."), [])
        self.assertEqual(figures.changed("[00:10] Ben: saat 14:30", "[00:10] Ben: Saat 14.30."), [])

    def test_a_list_is_three_figures(self):
        self.assertEqual(figures.changed("1,2,3", "1, 2, 3"), [])

    def test_text_without_figures(self):
        self.assertEqual(figures.changed("ıı merhaba yani", "Merhaba."), [])
        self.assertEqual(figures.changed("", ""), [])



class Reformatting(unittest.TestCase):
    """A cleanup that only writes a figure another way keeps its text."""

    def test_virgül_and_a_spaced_comma_are_the_decimal_point(self):
        self.assertEqual(figures.changed("birim fiyat 3, 60 lira", "Birim fiyat 3,60 TL."), [])
        self.assertEqual(figures.changed("3 virgül 60 lira", "3,60 TL"), [])
        self.assertEqual(figures.changed("yüzde on iki virgül beş", "%12,5"), [])
        self.assertEqual(figures.changed("sıfır virgül iki beş", "0,25"), [])

    def test_colloquial_prices(self):
        self.assertEqual(figures.changed("tanesi üç altmış", "Tanesi 3,60 TL."), [])
        self.assertEqual(figures.changed("iki lira elli", "2,50 TL"), [])
        self.assertEqual(figures.changed("yirmi lira elli kuruş", "20,50 TL"), [])
        self.assertEqual(figures.changed("20 lira 50 kuruş", "20,50 TL"), [])

    def test_digits_with_scale_words(self):
        self.assertEqual(figures.changed("12 milyon 500 bin TL", "12.500.000 TL"), [])
        self.assertEqual(figures.changed("2,5 milyar", "2 milyar 500 milyon"), [])
        self.assertEqual(figures.changed("2 bin 500 TL", "2.500 TL"), [])

    def test_suffix_chains(self):
        self.assertEqual(figures.changed("ayın on beşinde", "Ayın 15'inde."), [])
        self.assertEqual(figures.changed("yirmi dörtlü koli", "24'lü koli"), [])
        self.assertEqual(figures.changed("altılı paket", "6'lı paket"), [])
        self.assertEqual(figures.changed("iki bin yirmi altıdaki", "2026'daki"), [])
        self.assertEqual(figures.changed("dörde kadar", "4'e kadar"), [])
        self.assertEqual(figures.changed("ilk çeyrek", "1. çeyrek"), [])

    def test_halves(self):
        self.assertEqual(figures.changed("saat on dört buçukta", "Saat 14.30'da."), [])
        self.assertEqual(figures.changed("bin buçuk koli", "1.500 koli"), [])
        self.assertEqual(figures.changed("yarım milyon", "500.000"), [])

    def test_english_grouping(self):
        self.assertEqual(figures.changed("1,250,000 lira", "1.250.000 TL"), [])
        self.assertEqual(figures.changed("1,250.50 lira", "1.250,50 TL"), [])

    def test_a_month_named_in_a_date(self):
        self.assertEqual(figures.changed("15 Kasım 2026", "15.11.2026"), [])

    def test_a_said_repeat_may_be_dropped(self):
        self.assertEqual(figures.changed("3,60 3,60 TL", "3,60 TL"), [])
        self.assertEqual(figures.changed("on iki on iki koli", "12 koli"), [])

    def test_pronouns_that_start_like_ten(self):
        self.assertEqual(figures.changed("iki onun payı", "İkisi onun payı."), [])
        self.assertEqual(figures.changed("onlar iki gün sonra", "Onlar 2 gün sonra."), [])

    def test_a_quarter_a_said_point_and_a_fraction(self):
        self.assertEqual(figures.changed("çeyrek puan", "0,25 puan"), [])
        self.assertEqual(figures.changed("bir nokta beş milyon", "1,5 milyon"), [])
        self.assertEqual(figures.changed("üçte bir", "1/3"), [])
        self.assertEqual(figures.changed("dörtte üç", "3/4"), [])

    def test_number_words_written_together(self):
        self.assertEqual(figures.changed("beşyüz koli", "500 koli"), [])
        self.assertEqual(figures.changed("bin dokuzyüz", "1.900"), [])
        self.assertEqual(figures.changed("onbeşinde", "15'inde"), [])


class Misses(unittest.TestCase):
    """The changes the first version let through."""

    def test_a_scale_word_after_digits_is_part_of_the_figure(self):
        self.assertEqual(figures.changed("12 milyon TL", "12 milyar TL"),
                         ["12 milyar", "12 milyon"])
        self.assertEqual(figures.changed("1,5 milyon", "1,5"), ["1,5", "1,5 milyon"])
        self.assertEqual(figures.changed("2 bin koli", "2 koli"), ["2", "2 bin"])
        self.assertEqual(figures.changed("13 bin koli", "on üç koli"), ["13 bin"])

    def test_three_digits_after_a_dot_are_thousands(self):
        self.assertEqual(figures.changed("3.500 TL", "3,5 TL"), ["3,5", "3.500"])
        self.assertEqual(figures.changed("1.250 adet", "1,25 adet"), ["1,25", "1.250"])

    def test_a_date_keeps_its_order(self):
        self.assertEqual(figures.changed("15.11.2026", "11.15.2026"),
                         ["11.15.2026", "15.11.2026"])

    def test_swapped_figures(self):
        self.assertEqual(len(figures.changed("vade 30 gün oran %2", "Vade 2 gün, oran %30.")), 2)
        self.assertEqual(len(figures.changed("vade otuz gün oran yüzde iki",
                                             "Vade 2 gün, oran %30.")), 2)

    def test_a_repeat_dropped_with_a_false_start(self):
        """Every figure said is still there; the cleanup drops false starts."""
        self.assertEqual(figures.changed("13 Temmuz'da, ama 13 Tem-- bu olmuyor",
                                         "13 Temmuz'da; bu olmuyor."), [])
        self.assertEqual(figures.changed("3,60 TL ve 3,60 TL", "3,60 TL."), [])

    def test_a_changed_repeat(self):
        self.assertEqual(figures.changed("fiyat 3,60, toplam 3,60", "Fiyat 3,75, toplam 3,60."),
                         ["3,75"])

    def test_a_figure_said_in_words_and_dropped(self):
        self.assertEqual(figures.changed("iskonto yüzde beş, vade altmış gün",
                                         "Vade 60 gün."), ["beş"])
        self.assertEqual(figures.changed("vade altmış gün", "Vade 90 gün."), ["90", "altmış"])
        self.assertEqual(figures.changed("on iki koli", "Koli."), ["on iki"])

    def test_a_lone_one_is_not_a_figure(self):
        """"bir" is "a" far more often than it is one."""
        self.assertEqual(figures.changed("bir gün bir kişi geldi", "Günün birinde biri geldi."), [])

    def test_leading_zeros(self):
        self.assertEqual(figures.changed("0532 123 45 67", "532 123 45 67"), ["532", "0532"])


class Rereview(unittest.TestCase):
    """The holes the second look at the guard found."""

    def test_a_figure_copied_over_another_is_caught(self):
        """A dropped repeat is excused; a copy put in place of another is not."""
        self.assertEqual(figures.changed(
            "Birinci kalem 100 lira, ikinci kalem 100 lira, kargo 250 lira",
            "Birinci kalem 100 TL, ikinci kalem 250 TL, kargo 250 TL."), ["250"])
        self.assertEqual(figures.changed("fiyat 3,60, indirimli 3,75, toplam 3,60",
                                         "Fiyat 3,75, indirimli 3,75, toplam 3,60."),
                         ["3,75"])
        self.assertEqual(figures.changed("Fatura 100 lira, kargo 250 lira",
                                         "Fatura 100 TL, KDV 100 TL, kargo 250 TL."),
                         ["100"])
        self.assertEqual(figures.changed("10 koli gelsin, 20 koli değil 10 koli",
                                         "10 koli gelsin; 20 koli değil, 20 koli."),
                         ["20"])

    def test_a_list_is_not_a_stutter(self):
        self.assertEqual(figures.changed("koli adetleri 10, 10, 20",
                                         "Koli adetleri: 10, 20, 20."), ["20"])

    def test_a_stamp_without_a_speaker(self):
        self.assertEqual(figures.changed("[00:05] gündemde 3 madde var",
                                         "[00:05] Gündemde 3 madde var:"), [])
        self.assertEqual(figures.changed("[00:05] toplam 250 koli: yarın gelir",
                                         "[00:05] Toplam 2.500 koli: yarın gelir."),
                         ["2.500", "250"])

    def test_a_speaker_label_is_not_a_figure(self):
        self.assertEqual(figures.changed("[00:05] Konuşmacı 2: tamam", "Tamam."), [])
        self.assertEqual(figures.changed("[01:02:03] Ayşe-Nur Yılmaz 2: tamam", "Tamam."), [])

    def test_a_list_said_with_spoken_commas(self):
        self.assertEqual(figures.changed("vade on virgül yirmi virgül otuz gün",
                                         "Vade 10, 20, 30 gün."), [])
        self.assertEqual(figures.changed("bir virgül iki virgül üç", "1, 2, 3"), [])
        self.assertEqual(figures.changed("beş virgül on virgül on beş koli",
                                         "5, 10, 15 koli"), [])

    def test_digits_and_a_spoken_half(self):
        self.assertEqual(figures.changed("2 buçuk ton", "2,5 ton"), [])
        self.assertEqual(figures.changed("3 buçuk milyon lira", "3,5 milyon TL"), [])
        self.assertEqual(figures.changed("saat 2 buçukta", "Saat 2.30'da."), [])
        self.assertEqual(figures.changed("1,5 kilo", "1 buçuk kilo"), [])

    def test_a_range_said_in_words(self):
        self.assertEqual(figures.changed("iki yüz üç yüz lira arası", "200-300 TL arası"), [])
        self.assertEqual(figures.changed("bin iki bin koli", "1.000-2.000 koli"), [])
        self.assertEqual(figures.changed("on bin yirmi bin", "10.000-20.000"), [])
        self.assertEqual(figures.changed("dört beş yüz lira", "400-500 TL"), [])
        self.assertEqual(figures.changed(" ".join(["dokuz yüz"] * 15) + " koli",
                                         " ".join(["900"] * 15) + " koli"), [])

    def test_an_hour_written_with_its_minutes(self):
        self.assertEqual(figures.changed("saat 9'da", "Saat 09:00'da."), [])
        self.assertEqual(figures.changed("saat on dörtte", "Saat 14:00'te."), [])
        self.assertEqual(figures.changed("meet at 9", "Meet at 9:00."), [])


class Deferred(unittest.TestCase):
    """The forms the first versions read wrong, closed before release."""

    def test_a_two_digit_figure_with_a_leading_zero(self):
        self.assertEqual(figures.changed("05 numaralı oda", "5 numaralı oda"), [])
        self.assertEqual(figures.changed("0532 123 45 67", "532 123 45 67"), ["532", "0532"])

    def test_an_iso_date_rewritten_the_turkish_way(self):
        self.assertEqual(figures.changed("2026-11-05 tarihinde", "05.11.2026 tarihinde"), [])
        self.assertEqual(figures.changed("05.11.2026 tarihinde", "2026-11-05 tarihinde"), [])
        self.assertEqual(figures.changed("2026-11-05 tarihinde", "06.11.2026 tarihinde"),
                         ["06.11.2026", "2026", "11", "05"])

    def test_numbers_the_cleanup_puts_on_a_list(self):
        self.assertEqual(figures.changed("ilk olarak fiyat sonra vade",
                                         "1. Fiyat\n2. Vade"), [])
        self.assertEqual(figures.changed("fiyat 3,60 vade 30 gün",
                                         "1) Fiyat 3,60\n2) Vade 30 gün"), [])
        self.assertEqual(figures.changed("fiyat 3,60 vade 30 gün",
                                         "1. Fiyat 3,75\n2. Vade 30 gün"), ["3,75", "3,60"])

    def test_a_figure_that_starts_a_line_is_still_one(self):
        self.assertEqual(figures.changed("üçüncü çeyrekte", "4. çeyrekte"), ["4"])

    def test_english_number_words(self):
        self.assertEqual(figures.changed("twelve percent", "12%"), [])
        self.assertEqual(figures.changed("one hundred and twenty five thousand dollars",
                                         "125000 dollars"), [])
        self.assertEqual(figures.changed("we need forty-two boxes", "We need 42 boxes."), [])
        self.assertEqual(figures.changed("three point five million", "3.5 million"), [])
        self.assertEqual(figures.changed("forty two boxes", "forty-five boxes"),
                         ["forty two"])

    def test_a_fraction_as_a_share(self):
        self.assertEqual(figures.changed("dörtte bir", "%25"), [])
        self.assertEqual(figures.changed("dörtte üç", "0,75"), [])

    def test_a_pair_written_with_a_slash(self):
        self.assertEqual(figures.changed("yirmi dört yedi açık", "7/24 açık"), [])

    def test_digit_groups_written_together(self):
        self.assertEqual(figures.changed("0532 123 45 67", "0532 123 4567"), [])
        self.assertEqual(figures.changed("0532 123 4567", "0532 123 45 67"), [])
        self.assertEqual(figures.changed("12 500 TL", "12.500 TL"), [])

    def test_a_k_after_digits_is_thousands(self):
        self.assertEqual(figures.changed("150K euro", "150.000 €"), [])
        self.assertEqual(figures.changed("150K euro", "15.000 €"), ["15.000", "150 k"])

    def test_a_stamp_inside_a_sentence_is_a_figure(self):
        self.assertEqual(figures.changed("toplantıda [12:30] dedi", "Toplantıda [12:45] dedi."),
                         ["12:45", "12:30"])

    def test_a_block_too_dense_to_line_up_is_still_checked(self):
        import time
        raw = " ".join(["1 2"] * 3000)
        started = time.monotonic()
        self.assertEqual(figures.changed(raw, raw), [])
        self.assertEqual(figures.changed(raw, raw.replace("1 2", "1 7", 1)), ["7"])
        self.assertLess(time.monotonic() - started, 5)


class Odd(unittest.TestCase):
    def test_digits_the_tokenizer_does_not_read(self):
        self.assertEqual(figures.changed("on üzeri iki", "10²"), [])
        self.assertEqual(figures.changed("birinci madde", "① madde"), [])

    def test_a_long_text_is_quick(self):
        import time
        raw = " ".join(f"kalem {n} için {n},50 TL ve yüzde on iki iskonto, vade otuz gün"
                       for n in range(300))
        clean = raw.replace("yüzde on iki", "%12").replace("otuz gün", "30 gün")
        started = time.monotonic()
        self.assertEqual(figures.changed(raw, clean), [])
        self.assertLess(time.monotonic() - started, 5)


class MinorsReview(unittest.TestCase):
    """What the readings added for the minors must not let through."""

    def test_a_written_pair_swapped_is_caught(self):
        self.assertTrue(figures.changed("Borç oranı 2/3", "Borç oranı 3/2"))
        self.assertTrue(figures.changed("Ödeme 5/11 tarihinde", "Ödeme 11/5 tarihinde"))
        self.assertTrue(figures.changed("Invoice dated 3/4.", "Invoice dated 4/3."))

    def test_a_said_pair_written_with_a_slash_still_passes(self):
        self.assertEqual(figures.changed("yirmi dört yedi açık", "7/24 açık"), [])
        self.assertEqual(figures.changed("dörtte bir", "1/4"), [])

    def test_a_share_is_a_percent_not_a_bare_figure(self):
        self.assertTrue(figures.changed("Faiz dörtte bir puan arttı", "Faiz 25 puan arttı"))
        self.assertTrue(figures.changed("Saat dörtte iki kişi geldi, indirim on oldu.",
                                        "Saat dörtte iki kişi geldi, indirim 50 oldu."))
        self.assertEqual(figures.changed("dörtte bir", "%25"), [])
        self.assertEqual(figures.changed("dörtte bir", "25%"), [])
        self.assertEqual(figures.changed("dörtte bir", "yüzde 25"), [])
        self.assertEqual(figures.changed("dörtte üç", "0,75"), [])

    def test_two_short_groups_are_not_one_figure(self):
        self.assertTrue(figures.changed("Toplantıya 20 25 kişi", "Toplantıya 2025 kişi"))
        self.assertTrue(figures.changed("Sayfa 12 15 arası", "Sayfa 1215 arası"))
        self.assertEqual(figures.changed("0532 123 45 67", "0532 123 4567"), [])
        self.assertEqual(figures.changed("0532 123 4567", "0532 123 45 67"), [])
        self.assertEqual(figures.changed("12 500 TL", "12.500 TL"), [])


if __name__ == "__main__":
    unittest.main()
