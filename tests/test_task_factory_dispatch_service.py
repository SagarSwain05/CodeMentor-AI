import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from codementor.services import task_factory_dispatch_service as service


class TaskFactoryDispatchServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.environment = patch.dict(
            os.environ,
            {
                "TASK_FACTORY_ADMIN_TOKEN": "admin-secret",
                "TASK_FACTORY_GITHUB_TOKEN": "github-token",
            },
            clear=True,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    async def test_dispatch_requires_correct_admin_token(self):
        with patch.object(httpx, "AsyncClient") as client:
            with self.assertRaisesRegex(
                service.TaskFactoryDispatchError,
                "admin token is invalid",
            ):
                await service.dispatch_task_generation(
                    "type-validation",
                    "a" * 32,
                    "wrong-token",
                )
        client.assert_not_called()

    async def test_dispatch_rejects_unallowlisted_axis_and_request_id(self):
        with self.assertRaisesRegex(
            service.TaskFactoryDispatchError,
            "variation axes",
        ):
            await service.dispatch_task_generation(
                "not-an-axis",
                "a" * 32,
                "admin-secret",
            )
        with self.assertRaisesRegex(
            service.TaskFactoryDispatchError,
            "identifier",
        ):
            await service.dispatch_task_generation(
                "type-validation",
                "../invalid",
                "admin-secret",
            )

    async def test_dispatch_rejects_non_string_admin_token(self):
        with self.assertRaisesRegex(
            service.TaskFactoryDispatchError,
            "admin token is invalid",
        ):
            await service.dispatch_task_generation(
                "type-validation",
                "a" * 32,
                None,
            )

    async def test_dispatch_blocks_when_a_workflow_is_already_active(self):
        response = httpx.Response(200, json={"total_count": 1})
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = False
        client.get.return_value = response

        with patch.object(httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(
                service.TaskFactoryDispatchError,
                "already queued or running",
            ):
                await service.dispatch_task_generation(
                    "type-validation",
                    "a" * 32,
                    "admin-secret",
                )

        client.post.assert_not_awaited()

    async def test_dispatch_uses_fixed_workflow_and_never_returns_credentials(self):
        empty_runs = httpx.Response(200, json={"total_count": 0})
        accepted = httpx.Response(204)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = False
        client.get.side_effect = [empty_runs, empty_runs, empty_runs]
        client.post.return_value = accepted

        with patch.object(httpx, "AsyncClient", return_value=client):
            result = await service.dispatch_task_generation(
                "type-validation",
                "a" * 32,
                "admin-secret",
            )

        request = client.post.await_args
        self.assertIn(service.WORKFLOW_FILE, request.args[0])
        self.assertEqual(
            request.kwargs["json"],
            {
                "ref": "main",
                "inputs": {
                    "axis": "type-validation",
                    "request_id": "a" * 32,
                },
            },
        )
        self.assertEqual(
            request.kwargs["headers"]["Authorization"],
            "Bearer github-token",
        )
        self.assertNotIn("admin-secret", repr(result))
        self.assertEqual(result.request_id, "a" * 32)
        self.assertIn(service.WORKFLOW_FILE, result.workflow_url)

    async def test_missing_deployment_secrets_disable_generation(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(service.task_factory_generation_enabled())
            with self.assertRaisesRegex(
                service.TaskFactoryDispatchError,
                "not configured",
            ):
                await service.dispatch_task_generation(
                    "type-validation",
                    "a" * 32,
                    "admin-secret",
                )


if __name__ == "__main__":
    unittest.main()
