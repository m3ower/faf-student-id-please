"""Offline checks of the Moderation/DMs replication acceptance script (no Docker needed)."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_replication", ROOT / "scripts/verify_moderation_dms_replication.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ReplicationAcceptanceTest(unittest.TestCase):

    def env(self):
        return MODULE.synthetic_env(MODULE.required_variables(), "lab3-0.13.2", "lab3-0.13.0", "cHVibGlj", "admin-id")

    def test_every_required_variable_of_the_compose_chain_gets_a_value(self):
        names = MODULE.required_variables()
        # The variables this proof depends on are among the chain's required ones.
        for name in ("MODERATION_DB_PASSWORD", "MODERATION_DB_REPLICATION_PASSWORD", "DMS_REDIS_PASSWORD",
                     "DMS_REDIS_SENTINEL_PASSWORD", "DMS_INTERNAL_TOKEN", "REPLICATION_MODERATION_VERSION",
                     "REPLICATION_DMS_VERSION", "GATEWAY_JWT_PUBLIC_KEY_B64"):
            self.assertIn(name, names)
        env = self.env()
        self.assertTrue(names <= set(env))
        self.assertTrue(all(env[name] for name in names))

    def test_credentials_are_generated_distinct_and_long_enough(self):
        env = self.env()
        values = MODULE.secret_values(env)
        self.assertGreater(len(values), 20)
        self.assertEqual(len(values), len(set(values)))
        self.assertTrue(all(len(v) >= 32 and v.replace("-", "").replace("_", "").isalnum() for v in values))
        # A second run never reuses a credential of the first.
        self.assertFalse(set(values) & set(MODULE.secret_values(self.env())))

    def test_the_tested_images_and_placeholders(self):
        env = self.env()
        self.assertEqual(env["REPLICATION_MODERATION_VERSION"], "lab3-0.13.2")
        self.assertEqual(env["MODERATION_VERSION"], "lab3-0.13.2")
        self.assertEqual(env["REPLICATION_DMS_VERSION"], "lab3-0.13.0")
        self.assertEqual(env["GATEWAY_JWT_PUBLIC_KEY_B64"], "cHVibGlj")
        self.assertEqual(env["MODERATION_POLICY_ADMINS"], "admin-id")
        for name, value in env.items():
            if name.endswith("_IMAGE"):
                self.assertTrue(value.startswith("example.invalid/"), name)
        # Image names, versions and the public key are not secrets to scan logs for.
        scanned = set(MODULE.secret_values(env))
        self.assertNotIn(env["GATEWAY_JWT_PUBLIC_KEY_B64"], scanned)
        self.assertNotIn(env["REPLICATION_MODERATION_VERSION"], scanned)

    def test_the_proof_starts_the_shipped_overlay(self):
        overlay = (ROOT / "docker-compose.replication.yml").read_text(encoding="utf-8")
        for service in MODULE.PG_NODES + MODULE.REDIS_NODES + MODULE.SENTINELS + ["moderation-db-failover"]:
            self.assertIn(f"\n  {service}:\n", overlay)
        self.assertEqual(MODULE.FILES[-1], "docker-compose.replication.yml")


if __name__ == "__main__":
    unittest.main()
