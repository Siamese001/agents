#!/usr/bin/env python3
"""Unit tests for post-merge worktree and branch cleanup hook and tool.

Verifies:
1. `.githooks/post-merge` exists, is executable, and invokes `tools/prune_merged_chat_worktrees.py`.
2. `prune_merged_worktrees` removes a clean secondary worktree and deletes its local branch
   once the branch tip is merged into `main`.
3. `prune_merged_worktrees` preserves unmerged worktrees and branches.
4. `prune_merged_worktrees` preserves dirty worktrees (uncommitted changes) even if merged.
5. `prune_merged_worktrees` skips a worktree when `active_cwd` is inside that worktree.
6. Executing `.githooks/post-merge` inside a real temporary git repository after `git merge`
   automatically removes the merged worktree and branch.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.prune_merged_chat_worktrees import (
    get_merged_branches,
    list_worktrees,
    prune_merged_worktrees,
)

ROOT = Path(__file__).resolve().parents[1]


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=clean_env,
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )


class PostMergeCleanupTests(unittest.TestCase):
    def _init_repo_with_main(self, base_dir: Path) -> Path:
        repo = base_dir / "primary_repo"
        repo.mkdir(parents=True, exist_ok=True)
        _git(["init", "-b", "main"], cwd=repo)
        _git(["config", "user.email", "test@example.com"], cwd=repo)
        _git(["config", "user.name", "Test Operator"], cwd=repo)
        (repo / "README.md").write_text("# Main Repo\n", encoding="utf-8")
        _git(["add", "README.md"], cwd=repo)
        _git(["commit", "-m", "Initial commit on main"], cwd=repo)
        return repo

    def test_post_merge_hook_file_exists_and_references_pruner(self) -> None:
        hook_path = ROOT / ".githooks" / "post-merge"
        self.assertTrue(hook_path.is_file(), "Expected .githooks/post-merge to exist")
        content = hook_path.read_text(encoding="utf-8")
        self.assertIn("prune_merged_chat_worktrees.py", content)
        self.assertIn("--delete-merged", content)

    def test_prunes_merged_worktree_and_branch_and_preserves_unmerged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = self._init_repo_with_main(base)

            # 1. Create a feature branch worktree and commit a change
            merged_wt = base / "wt_merged_feature"
            _git(["worktree", "add", "-b", "codex-merged-feature", str(merged_wt), "main"], cwd=repo)
            (merged_wt / "feature.txt").write_text("merged work\n", encoding="utf-8")
            _git(["add", "feature.txt"], cwd=merged_wt)
            _git(["commit", "-m", "Add merged feature"], cwd=merged_wt)

            # 2. Create an unmerged feature branch worktree and commit a change
            unmerged_wt = base / "wt_unmerged_feature"
            _git(["worktree", "add", "-b", "codex-unmerged-feature", str(unmerged_wt), "main"], cwd=repo)
            (unmerged_wt / "unmerged.txt").write_text("unmerged work\n", encoding="utf-8")
            _git(["add", "unmerged.txt"], cwd=unmerged_wt)
            _git(["commit", "-m", "Add unmerged feature"], cwd=unmerged_wt)

            # Merge only codex-merged-feature into main
            _git(["merge", "--no-ff", "codex-merged-feature", "-m", "Merge codex-merged-feature"], cwd=repo)

            merged_set = get_merged_branches(repo, target_ref="main")
            self.assertIn("codex-merged-feature", merged_set)
            self.assertNotIn("codex-unmerged-feature", merged_set)

            # Dry run first
            dry = prune_merged_worktrees(repo, target_ref="main", delete_merged=False, active_cwd=repo)
            self.assertEqual(dry["status"], "DRY_RUN")
            self.assertEqual(len(dry["candidates"]), 1)
            self.assertEqual(dry["candidates"][0]["branch"], "codex-merged-feature")
            self.assertTrue(merged_wt.exists())

            # Execute cleanup
            res = prune_merged_worktrees(repo, target_ref="main", delete_merged=True, active_cwd=repo)
            self.assertEqual(res["status"], "CLEANED")
            self.assertIn(str(merged_wt), res["removed_worktrees"])
            self.assertIn("codex-merged-feature", res["deleted_branches"])

            # Verify merged worktree and branch are gone, while unmerged remains intact
            self.assertFalse(merged_wt.exists())
            self.assertTrue(unmerged_wt.exists())
            remaining_branches = _git(["branch", "--format=%(refname:short)"], cwd=repo).stdout.splitlines()
            self.assertNotIn("codex-merged-feature", remaining_branches)
            self.assertIn("codex-unmerged-feature", remaining_branches)

    def test_preserves_dirty_or_active_cwd_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = self._init_repo_with_main(base)

            dirty_wt = base / "wt_dirty"
            _git(["worktree", "add", "-b", "codex-dirty-branch", str(dirty_wt), "main"], cwd=repo)
            (dirty_wt / "dirty.txt").write_text("committed\n", encoding="utf-8")
            _git(["add", "dirty.txt"], cwd=dirty_wt)
            _git(["commit", "-m", "Commit before merge"], cwd=dirty_wt)

            _git(["merge", "--no-ff", "codex-dirty-branch", "-m", "Merge dirty branch"], cwd=repo)

            # Leave uncommitted untracked file in dirty_wt
            (dirty_wt / "untracked.txt").write_text("uncommitted work\n", encoding="utf-8")

            res_dirty = prune_merged_worktrees(repo, target_ref="main", delete_merged=True, active_cwd=repo)
            self.assertEqual(res_dirty["removed_worktrees"], [])
            self.assertTrue(any(s["reason"] == "dirty_worktree" for s in res_dirty["skipped"]))
            self.assertTrue(dirty_wt.exists())

            # Clean untracked file, but simulate active_cwd inside dirty_wt
            (dirty_wt / "untracked.txt").unlink()
            res_cwd = prune_merged_worktrees(repo, target_ref="main", delete_merged=True, active_cwd=dirty_wt)
            self.assertEqual(res_cwd["removed_worktrees"], [])
            self.assertTrue(any(s["reason"] == "active_cwd" for s in res_cwd["skipped"]))
            self.assertTrue(dirty_wt.exists())

    def test_git_post_merge_hook_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = self._init_repo_with_main(base)

            # Install .githooks/post-merge and tools/prune_merged_chat_worktrees.py into temp repo
            githooks_dir = repo / ".githooks"
            tools_dir = repo / "tools"
            githooks_dir.mkdir(parents=True, exist_ok=True)
            tools_dir.mkdir(parents=True, exist_ok=True)

            hook_src = (ROOT / ".githooks" / "post-merge").read_text(encoding="utf-8")
            tool_src = (ROOT / "tools" / "prune_merged_chat_worktrees.py").read_text(encoding="utf-8")

            hook_dst = githooks_dir / "post-merge"
            tool_dst = tools_dir / "prune_merged_chat_worktrees.py"
            hook_dst.write_text(hook_src, encoding="utf-8")
            tool_dst.write_text(tool_src, encoding="utf-8")
            hook_dst.chmod(0o755)
            tool_dst.chmod(0o755)
            # The pruner archives saved runs before removing a worktree, so it ships with its archive module.
            archive_src = (ROOT / "tools" / "worktree_run_archive.py").read_text(encoding="utf-8")
            (tools_dir / "worktree_run_archive.py").write_text(archive_src, encoding="utf-8")

            _git(["config", "core.hooksPath", ".githooks"], cwd=repo)
            _git(["add", ".githooks/post-merge", "tools/prune_merged_chat_worktrees.py", "tools/worktree_run_archive.py"], cwd=repo)
            _git(["commit", "-m", "Add post-merge hook"], cwd=repo)

            # Create a secondary worktree, commit on feature branch, then merge into main
            feat_wt = base / "wt_e2e_feature"
            _git(["worktree", "add", "-b", "codex-e2e-feature", str(feat_wt), "main"], cwd=repo)
            (feat_wt / "e2e.txt").write_text("e2e feature\n", encoding="utf-8")
            _git(["add", "e2e.txt"], cwd=feat_wt)
            _git(["commit", "-m", "E2E feature commit"], cwd=feat_wt)

            # Running `git merge` on `main` triggers `.githooks/post-merge` automatically
            merge_proc = _git(["merge", "--no-ff", "codex-e2e-feature", "-m", "Merge e2e feature"], cwd=repo)
            combined_out = merge_proc.stdout + merge_proc.stderr
            self.assertIn("Post-Merge Cleanup Complete", combined_out)

            # Verify worktree folder and local branch were automatically deleted by the git merge
            self.assertFalse(feat_wt.exists(), "Worktree directory should be removed by post-merge hook")
            branches = _git(["branch", "--format=%(refname:short)"], cwd=repo).stdout.splitlines()
            self.assertNotIn("codex-e2e-feature", branches)
            wt_paths = [str(w["path"]) for w in list_worktrees(repo)]
            self.assertNotIn(str(feat_wt), wt_paths)

    def test_teardown_and_prune_removes_merged_and_preserves_zero_commit_parallel_worktrees(self) -> None:
        """Verify merged .worktrees/<slug> and merged external worktrees are deleted while 0-commit parallel swarm/chat worktrees stay intact."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = self._init_repo_with_main(base)

            # 1. Create an in-repo .worktrees/<slug> worktree with a real commit
            in_repo_wt = repo / ".worktrees" / "test_in_repo_slug"
            in_repo_wt.parent.mkdir(parents=True, exist_ok=True)
            _git(["worktree", "add", "-b", "test/in-repo-slug", str(in_repo_wt), "main"], cwd=repo)
            (in_repo_wt / "in_repo.txt").write_text("in repo work\n", encoding="utf-8")
            _git(["add", "in_repo.txt"], cwd=in_repo_wt)
            _git(["commit", "-m", "test(scope): add in-repo worktree change"], cwd=in_repo_wt)

            # 2. Create an external worktree with a real commit that will also be merged
            ext_merged_wt = base / "external_worktrees" / "merged_ext_session"
            ext_merged_wt.parent.mkdir(parents=True, exist_ok=True)
            _git(["worktree", "add", "-b", "merged_ext_session", str(ext_merged_wt), "main"], cwd=repo)
            (ext_merged_wt / "ext_merged.txt").write_text("ext merged work\n", encoding="utf-8")
            _git(["add", "ext_merged.txt"], cwd=ext_merged_wt)
            _git(["commit", "-m", "test(scope): add external worktree change"], cwd=ext_merged_wt)

            # 3. Create a clean 0-commit parallel /swarm worktree at main (must NOT be deleted mid-flight)
            swarm_wt = base / ".gemini" / "antigravity" / "worktrees" / "agents" / "swarm-worker-12e6"
            swarm_wt.parent.mkdir(parents=True, exist_ok=True)
            _git(["worktree", "add", "-b", "swarm-worker-12e6", str(swarm_wt), "main"], cwd=repo)

            # Merge both committed branches into main
            _git(["merge", "--no-ff", "test/in-repo-slug", "-m", "Merge test/in-repo-slug"], cwd=repo)
            _git(["merge", "--no-ff", "merged_ext_session", "-m", "Merge merged_ext_session"], cwd=repo)

            # Execute prune from primary repo root
            res = prune_merged_worktrees(repo, target_ref="main", delete_merged=True, active_cwd=repo)
            self.assertEqual(res["status"], "CLEANED")
            self.assertFalse(in_repo_wt.exists(), "Expected in-repo .worktrees/<slug> directory to be deleted")
            self.assertFalse(ext_merged_wt.exists(), "Expected merged external worktree directory to be deleted")
            self.assertTrue(swarm_wt.exists(), "Expected 0-commit parallel /swarm worktree to remain intact")

            remaining_branches = _git(["branch", "--format=%(refname:short)"], cwd=repo).stdout.splitlines()
            self.assertNotIn("test/in-repo-slug", remaining_branches)
            self.assertNotIn("merged_ext_session", remaining_branches)
            self.assertIn("swarm-worker-12e6", remaining_branches)

    def test_provision_isolated_worktree_enforces_in_repo_boundary(self) -> None:
        """Verify provision_isolated_worktree rejects paths outside <repo_root>/.worktrees/."""
        from tools.pr_governance_core.worktree import (
            find_external_worktrees,
            is_within_in_repo_worktrees,
            provision_isolated_worktree,
        )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = self._init_repo_with_main(base)

            external_dir = base / "external_antigravity_wt" / "bad_wt"
            self.assertFalse(is_within_in_repo_worktrees(repo, external_dir))
            with self.assertRaises(ValueError):
                provision_isolated_worktree(repo, external_dir, "feat/external-rejected", "main")
            self.assertFalse(external_dir.exists())

            valid_dir = repo / ".worktrees" / "feat_valid_in_repo"
            self.assertTrue(is_within_in_repo_worktrees(repo, valid_dir))
            created = provision_isolated_worktree(repo, valid_dir, "feat/valid-in-repo", "main")
            self.assertTrue(created.is_dir())
            self.assertEqual(find_external_worktrees(repo), [])

            # Register an external worktree manually and verify find_external_worktrees detects it
            raw_ext = base / "raw_external_wt"
            _git(["worktree", "add", "-b", "feat/raw-ext", str(raw_ext), "main"], cwd=repo)
            externals = find_external_worktrees(repo)
            self.assertEqual(len(externals), 1)
            self.assertEqual(Path(externals[0]["path"]).resolve(), raw_ext.resolve())

    def test_consolidate_single_sidecar_worktree_deduplicates_platform_chat_branch_and_preserves_cwd_stub(self) -> None:
        """Verify Phase 0 consolidation removes duplicate platform chat branch and keeps CWD directory stub."""
        from tools.prune_merged_chat_worktrees import consolidate_single_sidecar_worktree

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = self._init_repo_with_main(base)

            # Simulate platform-provisioned chat worktree (.gemini/antigravity/worktrees/agents/implement_token_budget_agent)
            platform_wt = base / ".gemini" / "antigravity" / "worktrees" / "agents" / "implement_token_budget_agent"
            platform_wt.parent.mkdir(parents=True, exist_ok=True)
            _git(["worktree", "add", "-b", "implement_token_budget_agent", str(platform_wt), "main"], cwd=repo)

            # Consolidate into single canonical sidecar worktree
            target_wt = repo / ".worktrees" / "agents-cost-token-budget-20261101T130343Z"
            branch_name = "automation/agents-cost-token-budget-20261101T130343Z"
            res = consolidate_single_sidecar_worktree(
                repo_root=repo,
                worktree_dir=target_wt,
                branch_name=branch_name,
                target_ref="main",
                caller_cwd=platform_wt,
            )

            self.assertEqual(res["status"], "CONSOLIDATED")
            self.assertIn(str(platform_wt), res["deduplicated_worktrees"])
            self.assertIn("implement_token_budget_agent", res["deduplicated_branches"])
            self.assertIn(str(platform_wt), res["preserved_cwd_stubs"])

            # Verify the shell CWD directory stub still exists on disk (no `no such directory` failure)
            self.assertTrue(platform_wt.is_dir(), "Expected empty CWD stub directory to be preserved on disk")
            self.assertFalse((platform_wt / ".git").exists(), "Expected git worktree metadata to be removed from stub")

            # Verify strictly 1 secondary worktree branch exists in git
            active_wts = list_worktrees(repo)
            self.assertEqual(len(active_wts), 2)  # primary main + single canonical sidecar worktree
            wt_branches = [w.get("branch") for w in active_wts]
            self.assertEqual(wt_branches, ["main", branch_name])

            all_branches = _git(["branch", "--format=%(refname:short)"], cwd=repo).stdout.splitlines()
            self.assertNotIn("implement_token_budget_agent", all_branches)
            self.assertIn(branch_name, all_branches)

    def test_refresh_skills_graph_sqlite_if_changed_triggers_on_ssot_and_skips_unrelated(self) -> None:
        """Verify _refresh_skills_graph_sqlite_if_changed triggers only when fact_inventory SSOTs change."""
        from unittest import mock

        from tools.pr_governance_core.lifecycle import _refresh_skills_graph_sqlite_if_changed

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            mat = repo / "resume_graph_engine" / "src" / "apps_rg" / "fact_inventory" / "skills_graph" / "materializer.py"
            mat.parent.mkdir(parents=True, exist_ok=True)
            mat.write_text("# stub\n", encoding="utf-8")

            # 1. Unrelated file diff -> no-op
            with (
                mock.patch("tools.pr_governance_core.lifecycle.run_git", return_value="README.md\ntools/foo.py\n"),
                mock.patch("tools.pr_governance_core.lifecycle.subprocess.run") as mock_run,
            ):
                refreshed = _refresh_skills_graph_sqlite_if_changed(repo, "abc123")
                self.assertFalse(refreshed)
                mock_run.assert_not_called()

            # 2. Graph SSOT file diff -> triggers materializer
            fake_proc = subprocess.CompletedProcess(
                args=["python"],
                returncode=0,
                stdout="Refreshed augmented_skills_graph.sqlite (digest=0123456789abcdef)\n",
                stderr="",
            )
            with (
                mock.patch(
                    "tools.pr_governance_core.lifecycle.run_git",
                    return_value="resume_graph_engine/artifacts/apps_rg/fact_inventory/slalom_role_episode_bundles.json\n",
                ),
                mock.patch("tools.pr_governance_core.lifecycle.subprocess.run", return_value=fake_proc) as mock_run,
                mock.patch(
                    "tools.pr_governance_core.lifecycle.career_fact_freeze_working_tree_check",
                    return_value=(True, []),
                ) as tree_check,
            ):
                refreshed = _refresh_skills_graph_sqlite_if_changed(repo, "abc123")
                self.assertTrue(refreshed)
                tree_check.assert_called_once_with(repo)
                mock_run.assert_called_once()

            # 3. A frozen fact file edited in the working tree -> refused before the materializer is started
            with (
                mock.patch(
                    "tools.pr_governance_core.lifecycle.run_git",
                    return_value="resume_graph_engine/artifacts/apps_rg/fact_inventory/slalom_role_episode_bundles.json\n",
                ),
                mock.patch("tools.pr_governance_core.lifecycle.subprocess.run", return_value=fake_proc) as mock_run,
                mock.patch(
                    "tools.pr_governance_core.lifecycle.career_fact_freeze_working_tree_check",
                    return_value=(False, ["frozen file edited: bundles.json"]),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "Graph refresh refused: frozen file edited: bundles.json"):
                    _refresh_skills_graph_sqlite_if_changed(repo, "abc123")
                mock_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
