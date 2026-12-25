import io
import json
import math
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from open_centaur import sys1


def run_cli(args, reply):
    output = io.StringIO()
    code = 0
    with patch("sys.argv", ["sys1.py", *args]), redirect_stdout(output):
        with patch.object(sys1.LocalDecisionEngine, "_single_token_logprobs", side_effect=reply):
            try:
                sys1.main()
            except SystemExit as exit_status:
                code = exit_status.code
    return code, json.loads(output.getvalue())


class DecisionTests(unittest.TestCase):
    def test_malformed_or_duplicate_token_evidence_abstains(self):
        token = {"token": "Y", "logprob": math.log(0.3)}
        for evidence in [[None], [token, token], [{"token": 7}], [dict(token, logprob=0), dict(token, token="N")]]:
            with self.subTest(evidence=evidence):
                code, _ = run_cli(["--noul", "Admit?"], lambda *a, **kw: ("Y", evidence, 1))
                self.assertEqual(code, 3)

    def test_binary_abstains_when_supported_labels_have_less_than_half_the_mass(self):
        for logprob, expected_code in [(-10.0, 3), (math.log(0.5), 0)]:
            with self.subTest(logprob=logprob):
                evidence = [
                    {"token": "Y", "logprob": logprob},
                    {"token": "maybe", "logprob": math.log1p(-math.exp(logprob))},
                ]
                code, result = run_cli(["--noul", "Admit?"], lambda *a, **kw: ("Y", evidence, 1))
                answer = result["answers"]["noul_1"]
                self.assertEqual(code, expected_code)
                self.assertEqual(answer["value"], None if expected_code else True)
                self.assertEqual(answer["probability_true"], None if expected_code else 1.0)
                self.assertEqual(answer["confidence"], 0.0 if expected_code else 1.0)

    def test_binary_abstention(self):
        evidence = [{"token": "Y", "logprob": 0.0}]
        for text, tokens in [("Y", []), ("maybe", evidence), ("Y or N", evidence)]:
            with self.subTest(text=text):
                code, result = run_cli(["--noul", "Admit?"], lambda *a, **kw: (text, tokens, 1))
                answer = result["answers"]["noul_1"]
                self.assertEqual(code, 3)
                self.assertIsNone(answer["value"])
                self.assertIsNone(answer["probability_true"])
                self.assertEqual(answer["confidence"], 0.0)

    def test_combined_questions_exit_three_if_one_answer_abstains(self):
        for score_evidence in [[], [{"token": "4", "logprob": 0.0}]]:
            with self.subTest(score_evidence=score_evidence):
                def reply(system, prompt, **kwargs):
                    if "Is the layout readable?" in prompt:
                        return "Y", [{"token": "Y", "logprob": 0.0}], 1
                    self.assertIn("Rate the contrast.", prompt)
                    return "4", score_evidence, 1

                code, result = run_cli(
                    ["--noul", "Is the layout readable?", "--score", "Rate the contrast."], reply
                )
                self.assertEqual(code, 0 if score_evidence else 3)
                self.assertFalse(result["answers"]["noul_1"]["abstained"])
                self.assertEqual(result["answers"]["score_1"]["abstained"], not score_evidence)
