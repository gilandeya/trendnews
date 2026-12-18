"""اختبار الأنبوب كاملًا بمحاكاة الشبكة و Claude API (بلا أي طلب خارجي).

    python -m tests.test_pipeline
"""
from __future__ import annotations

import os

from tests.helpers import FAILED, PASSED, install_fakes
from tests.test_collect import (
    test_tokens_and_similarity,
    test_fetch_and_filter,
    test_image_filtering,
    test_image_report,
    test_card_second_badge_by_origin,
    test_footer_publisher_names,
    test_google_news_link_decode,
    test_trends,
    test_state_media,
    test_velocity,
    test_velocity_in_ranking,
    test_followups,
    test_find_previous_prefers_posted_over_offered,
    test_bucket_quotas,
    test_editorial_guardrails,
    test_extraction,
    test_analysis_grounding,
    test_analysis_cleaning,
    test_cluster_members,
    test_useful_bucket,
    test_health_guardrails,
    test_dedupe_memory,
    test_dedupe_threshold_separation,
    test_screen_merge_missing_api_key,
    test_appeal_factors,
    test_appeal_factors_affect_ranking,
    test_screen_truncation_retry,
    test_screen_for_selection_excludes_unscreened,
    test_rescore_no_double_add_on_horizon_widen,
    test_merge_group_titles_truncation_retry,
    test_radar_gate_check_dedupe,
    test_radar_preselect_fallback,
    test_radar_auto_publish_builds_card,
    test_collect_end_to_end,
    test_press_events,
    test_arabic_shaping,
    test_no_temperature_param,
    test_writer_usage_summary_cache_ratio,
)
from tests.test_review import (
    test_review_roundtrip,
    test_preselect_no_spend_before_selection,
    test_preselect_no_duplicate_across_runs,
    test_preselect_finalize,
    test_preselect_now_builds_card_before_publish,
    test_preselect_now_card_build_failure_keeps_pending,
    test_preselect_empty_selection_no_spend,
    test_preselect_drops_stale_candidates,
    test_preselect_two_boxes_now_and_draft_review,
    test_preselect_draft_review_image_swap_works,
    test_preselect_card_marker_and_selected_card_ids,
    test_preselect_image_line,
    test_preselect_image_line_count_and_cap,
    test_preselect_card_only_and_three_way_conflicts,
    test_preselect_card_build_failure_keeps_pending,
    test_preselect_translate_titles,
    test_preselect_translate_titles_truncation_retry,
    test_finalize_format_mismatch_no_silent_fail,
    test_publish_conflicting_labels_no_dispatch,
    test_writer_classifies_write_errors,
    test_finalize_external_failure_keeps_approved_no_feedback,
    test_finalize_editorial_rejection_removes_approved,
    test_publish_pending_selection_single_dispatch,
    test_manual_image,
    test_editable_caption_and_image_source,
    test_setimage_revives_failed_draft_only_when_image_was_the_cause,
    test_setimage_stores_manual_link_without_card,
    test_setimage_cli_sync_handles_cardless_draft,
    test_setimage_apply_image_keeps_origin_badge,
    test_publish_builds_cards_at_approval,
    test_card_second_badge_offset_with_nonempty_category,
    test_tall_card_layout_1161,
    test_title_kashida_1165,
    test_card_swap_1167,
    test_publish_card_search_term_from_image_query_en,
    test_request_search,
    test_request_and_radar_headlines,
    test_headlines_module,
    test_headlines_failure_keeps_draft_with_empty_list,
    test_review_sibling_alternate_line,
    test_setimage_rebuild_card_uses_all_image_candidates,
    test_setimage_rebuild_card_analysis_no_duplicate_badge,
    test_setimage_rebuild_card_news_category_and_path_badges_unaffected,
    test_publish_investigation_requires_review,
    test_no_reject_boxes_in_review_issues,
    test_publish_unapproved_becomes_rejected,
    test_decisions_records_rejected_unchecked_via_publish,
    test_review_card_and_back_boxes,
    test_publish_card_request_defers_to_final_review,
    test_publish_final_review_approve_publishes_without_rebuild,
    test_decisions_records_rejected_unchecked_via_final_review,
    test_publish_final_review_double_publish_guard,
    test_publish_final_review_back_request,
    test_publish_final_review_excludes_analysis_origin_from_news_path,
    test_publish_analysis_card_request_routes_to_own_final_review,
    test_publish_final_review_analysis_origin_routes_through_publish_ids,
    test_publish_final_review_analysis_cap_and_spacing_across_two_runs,
    test_publish_final_review_news_origin_immediate_no_cap,
    test_publish_final_review_mixed_origin_news_immediate_analysis_capped,
    test_publish_final_review_analysis_already_published_skipped,
    test_publish_final_review_analysis_unchecked_rejected_once_across_two_runs,
    test_first_comment,
    test_burst_inline_cap_zero_defers_without_sleep,
    test_burst_urgent_still_immediate_with_inline_cap_zero,
    test_scheduling,
    test_due_publishes_one_at_a_time,
    test_publish_skips_broken_draft_without_stopping_batch,
    test_burst_skips_broken_draft_without_spacing_sleep,
    test_publish_routes_youtube_origin_by_field_not_label,
    test_publish_routes_news_origin_unaffected,
    test_publish_routes_mixed_origins_in_same_issue,
    test_publish_urgent_only_defers_youtube_to_normal_job,
    test_open_review_excludes_youtube_and_broken_drafts,
    test_review_sort_by_score,
    test_open_review_orders_drafts_by_score,
    test_open_review_orders_candidates_by_score,
    test_publish_final_review_orders_by_score,
    test_collect_finalize_card_review_orders_by_score,
    test_origin_of_synonyms,
    test_names_unify_variant_spellings_through_real_pipeline,
    test_names_longest_variant_first_and_empty_config_noop,
    test_names_seen_records_raw_spelling_before_normalization,
    test_names_learn_cycle_writes_learned_and_next_draft_normalized,
    test_names_learn_rejects_inflection_and_different_and_remembers_rejection,
    test_names_learn_numeric_gate_blocks_weak_pair_before_model_call,
    test_names_learn_blocklist_blocks_new_and_disables_existing,
    test_names_learn_manual_alias_overrides_learned_conflict,
    test_names_learn_disabled_flag_keeps_manual_only,
    test_names_learn_model_failure_no_learning_logs_error_and_collect_survives,
    test_names_learn_runs_at_most_once_per_24_hours,
    test_names_learn_levenshtein_true_edit_distance_passes_where_positional_would_fail,
    test_insights_learned_names_section_format_and_empty_when_nothing_this_week,
    test_feedback_records_origin_and_screening_guidance_excludes_analysis,
    test_feedback_screening_guidance_excludes_not_selected,
    test_radar_writes_breaking_origin,
    test_request_writes_request_origin,
    test_decisions,
    test_decisions_scan_since_ignores_old_batch,
    test_decisions_candidate_scan,
    test_decisions_unselected_then_rejected,
    test_news_card_image_chain,
    test_web_search_stage,
    test_store_load_candidate_prefers_selection_issue,
    test_insights_analysis,
    test_insights_collect_includes_analysis_origin,
    test_insights_reels_section,
    test_insights_weakest_performing_section,
    test_insights_rejections_section,
    test_insights_recommendation_ids_and_choice_parsing,
    test_insights_sync_does_not_refresh_unchanged_decision,
    test_insights_closed_loop,
    test_insights_why_not_published_section,
    test_insights_parse_reason_choices,
    test_insights_reason_choice_updates_rejection_and_feeds_screening,
    test_insights_why_entry_shown_twice_then_drops,
    test_insights_reason_entry_id_stable_despite_order,
    test_insights_why_section_missing_state_file,
    test_insights_no_posts_still_shows_why_and_decisions,
    test_collect_feedback_rejects_analysis_draft_without_image,
    test_retention_sweep_ages_and_statuses,
    test_retention_publish_survives_deleted_draft,
    test_retention_insights_still_counts_kept_draft,
    test_retention_config_days_at_least_30,
    test_stages_module,
    test_stages_2_3_pipeline,
    test_stage1_return_pipeline,
    test_analysis_stages_pipeline,
    test_stage1_unified_pipeline,
    test_publish_one_facebook_failure_tags_stage,
    test_publish_gap_gate_core_scenarios,
    test_publish_ids_direct_defers_non_urgent_after_recent_publish,
    test_due_captures_gap_gate_deferred_draft_on_later_run,
    test_queued_drafts_includes_gap_deferred_analysis_and_guards_missing_image,
    test_open_review_revival_issue_single_and_no_duplicate,
    test_publish_revival_issue_full_flow,
    test_revival_end_to_end,
    test_open_review_revival_offered_twice_then_stops,
    test_publish_revival_analysis_batch_cap_defers_remainder,
    test_publish_revival_analysis_batch_seven_drafts_three_runs,
    test_publish_revival_mixed_news_and_analysis_batch,
    test_publish_revival_batch_member_fails_again_stays_offered,
)
from tests.test_article import (
    test_verify,
    test_verify_draft,
    test_check_originality_signals,
    test_check_originality_trim,
    test_check_originality_context,
    test_check_originality_wa_pronoun_and_min_core_revert,
    test_check_originality_quantity,
    test_check_originality_name_link,
    test_check_originality_grounded,
    test_check_originality_offending,
    test_evidence,
    test_article,
    test_article_statement_kind,
    test_article_merged_statement_gaps,
    test_article_statement_majority,
    test_article_part_support_error_report,
    test_article_support_sources_retry,
    test_article_split_statements,
    test_article_split_event_condition,
    test_article_mandatory_query_name,
    test_article_search_ladder,
    test_article_read_failure_substitution,
    test_article_wide_days,
    test_article_support_call_caching,
    test_article_source_fact_duplicate_index_on_topic,
    test_article_source_fact_topic_guard,
    test_article_source_fact_topic_guard_call_failure_admits,
    test_article_report_kind,
    test_article_generic_source_publisher,
    test_article_unsourced_entities,
    test_evidence_top_candidates,
    test_evidence_relevance_cap,
    test_evidence_relevance_display_matches_score,
    test_article_duplicate_query_reuse,
    test_article_longest_shared_run,
    test_article_reprint_exclusion,
    test_article_reprint_image_fallback,
    test_article_originality_retry,
    test_article_jargon_leak,
    test_article_language_note,
    test_article_mentioned_sources,
    test_article_fetch_failure_gap,
    test_article_snippet_only_sources,
    test_article_source_facts,
    test_article_source_facts_retry,
    test_article_naming_answer_retry,
    test_article_ask_model_with_retry,
    test_article_draft_investigation,
    test_article_no_min_facts_gate,
    test_article_grading_tiers,
)
from tests.test_youtube import (
    test_measure_channels,
    test_actions_block_script,
    test_proxy_config,
    test_reel_clip_probe,
    test_youtube_collect,
    test_youtube_extract,
    test_youtube_data_repo_paths,
    test_youtube_cluster,
    test_youtube_article,
    test_youtube_publish,
    test_youtube_image_news_photo,
    test_image_ladder_order,
    test_youtube_meta_probe,
    test_gemini_probe,
    test_gemini_reel_probe,
    test_meta_script_client,
    test_meta_topics,
    test_meta_topics_chapters,
    test_meta_topics_selection,
    test_meta_notify_remaining,
    test_meta_qa_plan_fallback_1900, test_meta_video_coverage_1916,
    test_meta_qa,
    test_meta_qa_gemini,
    test_meta_qa_table,
    test_meta_qa_in_flight,
    test_meta_reel_points,
    test_reel_1850_fixes,
    test_reel_1856_fixes,
    test_meta_original_search,
    test_tts_elevenlabs,
    test_reel_country_terms,
    test_reel_context_clips,
    test_meta_frame_condense, test_meta_frame_truncation_1885, test_reel_cost_cut, test_meta_verify, test_reel_hollow_1890, test_reel_1895_fixes,
    test_meta_answers_analysts_1904, test_meta_verify_deadline_1904, test_meta_verify_sections_0712, test_meta_verify_progress_2108,
    test_reel_map_autodetect_clash_json,
    test_meta_actor_originals_1868,
    test_reel_scenario_fallbacks_1313,
    test_reel_context_beats_1313b,
    test_reel_like_bar_1313c, test_reel_1913_fixes, test_reel_1913b_fixes, test_reel_follow_identity_c28, test_reel_render_budget_1922, test_reel_deadline_cache_1919, test_reel_skip_bad_clip_1919, test_reel_continuous_bg_2011, test_reel_dubbed_actor_2011, test_reel_orphan_question_2011, test_meta_qa_depth_1938, test_reel_auto_continue_1954, test_reel_offscreen_mapverify_2011, test_voice_probe_2011, test_narrator_voices_2111, test_reel_tone_hook_2111b, test_reel_download_watchdog_2211, test_reel_follow_fragmented_2211, test_reel_breath_pauses_2211, test_meta_original_native_2211, test_reel_figures_map_drift_2211, test_meta_echo_2311, test_meta_echo_1988, test_meta_echo_units_2005, test_reel_crop_recenter_2007, test_meta_echo_pair_2511, test_meta_echo_masters_2511, test_clip_drops_1991, test_llm_default_client_2511, test_foreign_name_waqf_2511, test_reel_map_tour_2511, test_reel_quote_2311, test_reel_cartoon_2311, test_reel_notes_2013, test_reel_notes_2020, test_reel_offscreen_witness_2020, test_reel_speech_edges_2116, test_reel_last_word_kept_0912, test_reel_lux_window_0912, test_reel_sfx_0912, test_reel_sfx_mix_0912, test_reel_sfx_designed_0912, test_reel_spark_0912, test_meta_context_repeat_2116, test_reel_footage_bg_2116, test_reel_notes_2116, test_meta_retry_failed_videos_2121, test_gemini_safety_2121, test_reel_notes_2027, test_reel_notes_2031, test_reel_notes_2039, test_reel_notes_2044, test_reel_taa_marbuta_2711, test_reel_context_rebuild_2811, test_reel_cartoon_scene_2811, test_reel_cartoon_exclusive_2101, test_reel_cartoon_reading_2054, test_reel_cartoon_safe_2059, test_reel_cartoon_always_0312, test_reel_cartoon_brief_0912, test_cartoon_bg_fallback_2150, test_reel_ukraine_0912, test_reel_retention_1012, test_reel_resources_1012, test_reel_ffmpeg_guard_172, test_reel_separate_audio_172, test_reel_panel_segments_173, test_reel_voice_card_1012, test_reel_job_start_177, test_reel_join_frames_178, test_reel_corner_logo_1712, test_cartoon_title_ideas_0912, test_reel_notes_0912, test_collect_keep_dirs_0412, test_reel_face_redo_map_box_0412, test_reel_wide_tashkeel_0812, test_reel_same_person_model_0412, test_library_speaker_proof_0712, test_library_audit_0712, test_reel_clash_1929,
    test_reel_question_wording_1313d,
    test_reel_timeline_clash_1881,
    test_reel_fail_reselect_1881,
    test_meta_script,
    test_youtube_channel_handles,
)
from tests.test_guards_golden import (test_guards_golden, test_important_false_guard,
                                      test_important_write_guards, test_names_audit_guards,
                                      test_analysis_attribution_guards,
                                      test_analysis_attribution_pipeline,
                                      test_important_1282_guards, test_important_1288_guards,
                                      test_important_1291_guards, test_important_1293_guards,
                                      test_important_1298_guards, test_important_1304_guards,
                                      test_important_1309_guards, test_important_1316_guards,
                                      test_important_h7_guards,
                                      test_names_placeholder_guards, test_names_audit_1322_guards,
                                      test_analysis_editor_guards, test_editor_shared_1327_guards,
                                      test_editor_news_breaking_guards, test_reel_structure_guards,
                                      test_reel_script_guards, test_reel_speaker_audit_guards, test_face_detection_f1_guards,
                                      test_reel_identity_r2c_guards,
                                      test_reel_probe_r3a_guards, test_reel_tts_r3a3_guards,
                                      test_reel_render_r3b1_guards, test_reel_lowerthird_f1b_guards,
                                      test_reel_script_r2d_guards, test_analysis_go1_reopen_guards,
                                      test_reel_render_r3b1c_guards, test_reel_transitions_r3b1d_guards,
                                      test_reel_typewriter_r3b2a_guards, test_reel_no_partial_r3b2a2_guards,
                                      test_reel_clip_streams_r3b2a3_guards, test_reel_cover_auto_r3b2a4_guards,
                                      test_reel_background_r3b2b_guards, test_reel_music_r3b2c_guards,
                                      test_llm_haiku55_guards, test_reel_text_r5a_guards,
                                      test_speed_t1_guards, test_reel_r5a2_guards, test_reel_speaker_r5b_guards,
                                      test_reel_hook_r5c1_guards, test_reel_speaker_vision_r5b2_guards,
                                      test_reel_speaker_gesture_r5b3_guards,
                                      test_reel_truncation_r5e_guards, test_reel_clip_fallback_r5f_guards,
                                      test_reel_hook_search_r5c2_guards, test_reel_fonts_r5g_guards,
                                      test_reel_hook_script_r5c3_guards, test_reel_narration_bg_r5d1_guards,
                                      test_reel_chyron_name_kind_r5b4_guards, test_reel_broll_r5d2_guards,
                                      test_reel_script_keys_r5d3_guards, test_reel_review_r4a_guards,
                                      test_reel_publish_r4b_guards, test_w1_per_candidate_issue_guards,
                                      test_w3_reopened_selection_guards,
                                      test_w2a_return_to_selection_guards,
                                      test_w2b_back_from_final_review_guards,
                                      test_w4_reel_autorender_guards, test_r4d_reel_block_guards,
                                      test_reel_quote_outro_r5h_guards, test_reel_open_p1a_guards,
                                      test_reel_closing_p1a2_guards, test_reel_hook_strong_p1b_guards,
                                      test_reel_script_v2_p2a_guards, test_reel_qcard_p2b_guards,
                                      test_reel_panel_p2c1_guards,
                                      test_reel_panel_p2c2_guards, test_reel_r6_guards,
                                      test_timestamps_t1a_guards, test_timestamps_t1b_guards,
                                      test_reel_long_l1_guards, test_w5_render_dispatch_after_push_guards,
                                      test_reel_debate_fit_r7_guards, test_reel_transcript_r8_guards,
                                      test_reel_speaker_q1_guards, test_reel_context_broll_q2_guards,
                                      test_reel_lower_graphics_q3_guards,
                                      test_editor_revise_e1_guards, test_reel_perspectives_q4_guards,
                                      test_reel_faithful_q5_guards, test_reel_thought_span_q6_guards,
                                      test_reel_subject_q7_guards, test_reel_retry_condense_q8_guards,
                                      test_reel_persian_editor_retry_q9_guards,
                                      test_reel_approx_host_sorry_q10_guards,
                                      test_reel_chyron_verified_q11_guards,
                                      test_reel_roster_attribution_q12_guards,
                                      test_reel_exact_q13_guards, test_reel_exact_q13b_guards, test_names_n1_guards,
                                      test_reel_face_check_q14_guards, test_reel_roster_host_q15_guards,
                                      test_reel_roster_cache_q16_guards, test_speaker_map_s0_guards,
                                      test_reel_speaker_map_s4_guards, test_reel_exact_fuzzy_s7_guards, test_reel_gemini_speaker_guards, test_reel_clause_lines_guards, test_reel_band_inline_guards, test_reel_logo_motion_guards, test_reel_band_channel_latin_guards, test_reel_band_orientation_guards,
    test_reel_band_latin_gold_guards,
    test_reel_context_words_guards,
    test_reel_cost_ledger_guards,
    test_reel_clash_hook_guards,
    test_reel_bg_track_guards,
    test_reel_bg_loop_guards,
    test_reel_bg_trend_guards,
                                      test_reel_place_file_s8_guards,
                                      test_reel_map_consistency_s9_guards,
                                      test_reel_fb_safe_s10_guards,
                                      test_reel_rerender_stale_s11_guards, test_reel_no_credits_s12_guards,
                                      test_reel_r14_guards, test_reel_band_attach_s13_guards,
                                      test_youtube_bites_v0_guards,
                                      test_youtube_bites_v0b_guards,
                                      test_youtube_bites_v0c_guards,
                                      test_youtube_transcripts_v1_guards,
                                      test_reel_only_selection_v3_guards,
                                      test_reel_script_repair_v4_guards,
                                      test_reel_saved_transcript_v5_guards,
                                      test_reel_hormuz_fixes_guards,
                                      test_reel_bites_followups_guards,
                                      test_frozen_window_1756_guards,
                                      test_sentence_speaker_1758_guards,
                                      test_host_reads_quote_1758c_guards,
                                      test_end_check_batches_1763_guards,
                                      test_reel_fit_weak_headlines_guards,
                                      test_coherence_start_1770_guards,
                                      test_reel_round_logo_pause_guards, test_bite_audio_a_guards,
                                      test_clean_screen_text_1779_guards, test_bite_audio_sections_guards,
                                      test_reel_context_maps_guards, test_bites_health_guards,
                                      test_speaker_map_sections_guards, test_reel_code_picks_guards,
                                      test_bites_open_end_retry_guards, test_proxy_quota_stop_guards, test_collect_fetch_off_guards, test_first_comment_off_guards,
                                      test_reel_question_first_guards)
from tests.test_names_audit import (test_names_audit_brave_counter, test_names_audit_other_sites,
                                    test_names_audit_pipeline,
                                    test_names_audit_prevention_writer, test_names_audit_review_learning)
from tests.test_important import (test_important_1203, test_important_1205, test_important_1207, test_important_1217, test_important_1221, test_important_1225, test_important_1229, test_important_1233, test_important_1282,
                                  test_important_1210, test_important_1212, test_important_1214,
                                  test_important_pipeline, test_important_same_event_and_excerpts,
                                  test_important_search_and_extract)


def main() -> int:
    # الحزمة يجب أن تنجح بمعزل عن بيئة GitHub الحقيقية (Issue #959) —
    # اختبار لا يعطّل نداء شبكة GitHub حقيقيًا (review.py: env(...,
    # required=True)) قد ينجح صدفة هنا لأن GITHUB_TOKEN/GITHUB_REPOSITORY
    # الحقيقيين متوفّران في جلسة Actions، لكنه ينهار خارجها. أي اختبار
    # يحتاج أحد هذه المتغيرات يضبط قيمة وهمية بنفسه.
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REF_NAME"):
        os.environ.pop(var, None)

    install_fakes()
    print("\n── ترميز العناوين والتشابه ──")
    test_tokens_and_similarity()
    print("\n── الجلب والترشيح والترتيب ──")
    test_fetch_and_filter()
    print("\n── استخراج نصوص المقالات ──")
    test_extraction()
    print("\n── تأصيل التحليل ──")
    test_analysis_grounding()
    test_analysis_cleaning()
    test_cluster_members()
    print("\n── المحتوى النافع ──")
    test_useful_bucket()
    print("\n── ضوابط المحتوى الصحي ──")
    test_health_guardrails()
    print("\n── حصص التصنيفات ──")
    test_bucket_quotas()
    print("\n── الضوابط التحريرية ──")
    test_editorial_guardrails()
    print("\n── سرعة الانتشار ──")
    test_velocity()
    test_velocity_in_ranking()
    print("\n── المتابعات ──")
    test_followups()
    test_find_previous_prefers_posted_over_offered()
    print("\n── ذاكرة منع التكرار ──")
    test_dedupe_memory()
    test_dedupe_threshold_separation()
    print("\n── تدهور آمن عند غياب مفتاح API ──")
    test_screen_merge_missing_api_key()
    print("\n── عوامل الجذب التحريرية الثلاثة (Issue #876) ──")
    test_appeal_factors()
    print("\n── عوامل الجذب تؤثر في الترتيب الفعلي (Issue #881) ──")
    test_appeal_factors_affect_ranking()
    print("\n── سقف رد الفرز يُحسب من حجم الدفعة، وإعادة المحاولة عند القطع (Issue #1047) ──")
    test_screen_truncation_retry()
    print("\n── غير المفروز لا يدخل قائمة الاختيار + حدّ القرب/الأثر التحريري (Issue #1086) ──")
    test_screen_for_selection_excludes_unscreened()
    print("\n── أوزان الجذب لا تُضاف مرتين عند توسيع الأفق (Issue #1088) ──")
    test_rescore_no_double_add_on_horizon_widen()
    print("\n── سقف رد الدمج الدلالي يُحسب من عدد العناوين، وإعادة المحاولة عند القطع (Issue #1063) ──")
    test_merge_group_titles_truncation_retry()
    print("\n── كاشف تكرار النشر التلقائي (الرادار) ──")
    test_radar_gate_check_dedupe()
    test_radar_preselect_fallback()
    test_radar_auto_publish_builds_card()
    print("\n── ترشيح الصور ──")
    test_image_filtering()
    test_image_report()
    print("\n── الملصق الثاني على البطاقة (cards:) ──")
    test_card_second_badge_by_origin()
    test_footer_publisher_names()
    print("\n── فكّ روابط Google News الوسيطة ──")
    test_google_news_link_decode()
    print("\n── إشارة Google Trends ──")
    test_trends()
    print("\n── وسم الإعلام الرسمي ──")
    test_state_media()
    print("\n── النص العربي والصور ──")
    test_arabic_shaping()
    print("\n── الأنبوب الكامل ──")
    test_collect_end_to_end()
    test_press_events()
    print("\n── دورة المراجعة ──")
    test_review_roundtrip()
    print("\n── نقطة التوقف قبل الصياغة (preselect) ──")
    test_preselect_no_spend_before_selection()
    test_preselect_no_duplicate_across_runs()
    test_preselect_finalize()
    test_preselect_now_builds_card_before_publish()
    test_preselect_now_card_build_failure_keeps_pending()
    test_preselect_empty_selection_no_spend()
    test_preselect_drops_stale_candidates()
    print("\n── مربعان لكل مرشح + ترجمة العناوين (Issue #319) ──")
    test_preselect_two_boxes_now_and_draft_review()
    test_preselect_draft_review_image_swap_works()
    test_preselect_card_marker_and_selected_card_ids()
    test_preselect_image_line()
    test_preselect_image_line_count_and_cap()
    test_preselect_card_only_and_three_way_conflicts()
    test_preselect_card_build_failure_keeps_pending()
    test_preselect_translate_titles()
    print("\n── سقف رد ترجمة العناوين يُحسب من عددها، وإعادة المحاولة عند القطع (Issue #1063) ──")
    test_preselect_translate_titles_truncation_retry()
    test_finalize_format_mismatch_no_silent_fail()
    test_publish_conflicting_labels_no_dispatch()
    print("\n── عطل خارجي عند الصياغة مقابل رفض تحريري (preselect) ──")
    test_writer_classifies_write_errors()
    test_finalize_external_failure_keeps_approved_no_feedback()
    test_finalize_editorial_rejection_removes_approved()
    test_publish_pending_selection_single_dispatch()
    print("\n── الرابط في التعليق الأول ──")
    test_manual_image()
    test_editable_caption_and_image_source()
    test_setimage_revives_failed_draft_only_when_image_was_the_cause()
    test_request_search()
    print("\n── عناوين مقترحة مشتركة لمسارات الأخبار/الطلب/التحقق/المقال (Issue #756) ──")
    test_headlines_module()
    test_request_and_radar_headlines()
    test_headlines_failure_keeps_draft_with_empty_list()
    print("\n── التحقق من مقال ملصق ──")
    test_verify()
    print("\n── صياغة مسودة من المؤكَّد وحده (التحقق، المرحلة 2) ──")
    test_verify_draft()
    print("\n── فحص الأصالة: إعفاءا تكرار المصدر ووثيقة أخرى مقروءة ──")
    test_check_originality_signals()
    print("\n── فحص الأصالة: تقليم حدّي بقيد نحوي قبل الرفض ──")
    test_check_originality_trim()
    print("\n── فحص الأصالة: تجريد «الـ»، حد التقليم الأدنى، والجملة الكاملة عند الرفض ──")
    test_check_originality_context()
    print("\n── فحص الأصالة: إرجاع min_core إلى 5 + فجوة ضمائر «وهو» ──")
    test_check_originality_wa_pronoun_and_min_core_revert()
    test_check_originality_quantity()
    print("\n── فحص الأصالة: نواة ربط تسمية (تعليق الموافقة السادس عشر) ──")
    test_check_originality_name_link()
    print("\n── فحص الأصالة: الإعفاء الرابع — واقعة مسندة أُعطيت للكاتب ──")
    test_check_originality_grounded()
    print("\n── فحص الأصالة: القيمة الرابعة offending لمحاولة صياغة ثانية ──")
    test_check_originality_offending()
    print("\n── محرك البحث والقراءة المشترك (evidence.py) ──")
    test_evidence()
    print("\n── مقال من المصادر ──")
    test_article()
    test_article_statement_kind()
    test_article_merged_statement_gaps()
    test_article_statement_majority()
    test_article_part_support_error_report()
    test_article_support_sources_retry()
    test_article_split_statements()
    test_article_split_event_condition()
    test_article_mandatory_query_name()
    test_article_search_ladder()
    test_article_read_failure_substitution()
    test_article_wide_days()
    test_article_support_call_caching()
    test_article_source_fact_duplicate_index_on_topic()
    test_article_source_fact_topic_guard()
    test_article_source_fact_topic_guard_call_failure_admits()
    test_article_report_kind()
    test_article_generic_source_publisher()
    test_article_unsourced_entities()
    test_evidence_top_candidates()
    test_evidence_relevance_cap()
    test_evidence_relevance_display_matches_score()
    test_article_duplicate_query_reuse()
    test_article_longest_shared_run()
    test_article_reprint_exclusion()
    test_article_reprint_image_fallback()
    test_article_originality_retry()
    test_article_jargon_leak()
    test_article_language_note()
    test_article_mentioned_sources()
    test_article_fetch_failure_gap()
    test_article_snippet_only_sources()
    test_article_source_facts()
    test_article_source_facts_retry()
    test_article_naming_answer_retry()
    print("\n── سقالة نداء النموذج الموحَّدة article._ask_model_with_retry (Issue #1112) ──")
    test_article_ask_model_with_retry()
    print("\n── منشور «تحقيق» من outcome._write_article (Issue #765) ──")
    test_article_draft_investigation()
    print("\n── إلغاء القاعدة 7: المقال لا يمتنع لقلة الوقائع (Issue #814 جزء 1) ──")
    test_article_no_min_facts_gate()
    test_article_grading_tiers()
    test_review_sibling_alternate_line()
    test_setimage_rebuild_card_uses_all_image_candidates()
    print("\n── شارة مكررة على بطاقة التحليل بعد إعادة بناء عبر setimage (Issue #1044) ──")
    test_setimage_rebuild_card_analysis_no_duplicate_badge()
    test_setimage_rebuild_card_news_category_and_path_badges_unaffected()
    test_publish_investigation_requires_review()
    test_no_reject_boxes_in_review_issues()
    test_publish_unapproved_becomes_rejected()
    print("\n── الرفض الضمني (عدم الاعتماد) يُسجَّل في decisions.json (Issue #954) ──")
    test_decisions_records_rejected_unchecked_via_publish()
    print("\n── مراجعة نهائية للبطاقة قبل النشر (Issue #858) ──")
    test_review_card_and_back_boxes()
    test_publish_card_request_defers_to_final_review()
    test_publish_final_review_approve_publishes_without_rebuild()
    test_decisions_records_rejected_unchecked_via_final_review()
    test_publish_final_review_double_publish_guard()
    test_publish_final_review_back_request()
    print("\n── إدخال مسار التحليل في دورة المراجعة الموحَّدة (Issue #1000) ──")
    test_publish_final_review_excludes_analysis_origin_from_news_path()
    test_publish_analysis_card_request_routes_to_own_final_review()
    test_publish_final_review_analysis_origin_routes_through_publish_ids()
    print("\n── سقف/تباعد مسار التحليل في Issue المراجعة النهائية (Issue #1008) ──")
    test_publish_final_review_analysis_cap_and_spacing_across_two_runs()
    test_publish_final_review_news_origin_immediate_no_cap()
    test_publish_final_review_mixed_origin_news_immediate_analysis_capped()
    test_publish_final_review_analysis_already_published_skipped()
    test_publish_final_review_analysis_unchecked_rejected_once_across_two_runs()
    test_first_comment()
    print("\n── نشر الدفعة بلا انتظار داخل مهمة urgent ──")
    test_burst_inline_cap_zero_defers_without_sleep()
    test_burst_urgent_still_immediate_with_inline_cap_zero()
    print("\n── الجدولة في أوقات الذروة ──")
    test_scheduling()
    test_due_publishes_one_at_a_time()
    print("\n── مسودة ناقصة لا تُسقط دفعة النشر أو فتح الـ Issue (Issue #707) ──")
    test_publish_skips_broken_draft_without_stopping_batch()
    test_burst_skips_broken_draft_without_spacing_sleep()
    test_open_review_excludes_youtube_and_broken_drafts()
    print("\n── ترتيب المرشحين والمسودات بالدرجة تنازليًا في العرض (Issue #874) ──")
    test_review_sort_by_score()
    test_open_review_orders_drafts_by_score()
    test_open_review_orders_candidates_by_score()
    test_publish_final_review_orders_by_score()
    test_collect_finalize_card_review_orders_by_score()
    print("\n── حقل origin المعياري وstore.origin_of (Issue #749) ──")
    test_origin_of_synonyms()
    print("\n── توحيد رسم أسماء الأعلام عند الحفظ (Issue #1070) ──")
    test_names_unify_variant_spellings_through_real_pipeline()
    test_names_longest_variant_first_and_empty_config_noop()
    print("\n── معجم أسماء يتعلّم نفسه (Issue #1074) ──")
    test_names_seen_records_raw_spelling_before_normalization()
    test_names_learn_cycle_writes_learned_and_next_draft_normalized()
    test_names_learn_rejects_inflection_and_different_and_remembers_rejection()
    test_names_learn_numeric_gate_blocks_weak_pair_before_model_call()
    test_names_learn_blocklist_blocks_new_and_disables_existing()
    test_names_learn_manual_alias_overrides_learned_conflict()
    test_names_learn_disabled_flag_keeps_manual_only()
    test_names_learn_model_failure_no_learning_logs_error_and_collect_survives()
    test_names_learn_runs_at_most_once_per_24_hours()
    test_names_learn_levenshtein_true_edit_distance_passes_where_positional_would_fail()
    test_insights_learned_names_section_format_and_empty_when_nothing_this_week()
    test_feedback_records_origin_and_screening_guidance_excludes_analysis()
    test_feedback_screening_guidance_excludes_not_selected()
    test_radar_writes_breaking_origin()
    test_request_writes_request_origin()
    print("\n── التوجيه بالأصل لا بالوسم عند approved (Issue #740) ──")
    test_publish_routes_youtube_origin_by_field_not_label()
    test_publish_routes_news_origin_unaffected()
    test_publish_routes_mixed_origins_in_same_issue()
    test_publish_urgent_only_defers_youtube_to_normal_job()
    print("\n── سجل القرارات التراكمي (Issue #583، المرحلة الأولى) ──")
    test_decisions()
    print("\n── decisions.scan_since يتجاهل الدفعة القديمة (Issue #954) ──")
    test_decisions_scan_since_ignores_old_batch()
    test_decisions_candidate_scan()
    test_decisions_unselected_then_rejected()
    test_news_card_image_chain()
    test_web_search_stage()
    test_store_load_candidate_prefers_selection_issue()
    print("\n── تحليل الأداء ──")
    test_insights_analysis()
    test_insights_collect_includes_analysis_origin()
    test_insights_reels_section()
    print("\n── تقرير الأداء: أضعف أداءً وقائمة المرفوضات (Issue #769) ──")
    test_insights_weakest_performing_section()
    test_insights_rejections_section()
    print("\n── تقرير الأداء: المقترحات كخيارات + الحلقة المغلقة (Issue #769) ──")
    test_insights_recommendation_ids_and_choice_parsing()
    test_insights_sync_does_not_refresh_unchanged_decision()
    test_insights_closed_loop()
    print("\n── تقرير الأداء: لماذا لم تنشر هذه؟ (Issue #843) ──")
    test_insights_why_not_published_section()
    test_insights_parse_reason_choices()
    test_insights_reason_choice_updates_rejection_and_feeds_screening()
    test_insights_why_entry_shown_twice_then_drops()
    test_insights_reason_entry_id_stable_despite_order()
    test_insights_why_section_missing_state_file()
    test_insights_no_posts_still_shows_why_and_decisions()
    print("\n── تحصين القرّاء الأربعة أمام مسودة تحليل بلا حقل image (Issue #749) ──")
    test_setimage_stores_manual_link_without_card()
    test_setimage_cli_sync_handles_cardless_draft()
    test_collect_feedback_rejects_analysis_draft_without_image()
    print("\n── حذف دوري لما تجاوز نافذة الاحتفاظ (Issue #956) ──")
    test_retention_sweep_ages_and_statuses()
    test_retention_publish_survives_deleted_draft()
    test_retention_insights_still_counts_kept_draft()
    test_retention_config_days_at_least_30()
    print("\n── إحياء منشورات فشل نشرها على فيسبوك (Issue #959) ──")
    test_publish_one_facebook_failure_tags_stage()
    test_publish_gap_gate_core_scenarios()
    test_publish_ids_direct_defers_non_urgent_after_recent_publish()
    test_due_captures_gap_gate_deferred_draft_on_later_run()
    test_queued_drafts_includes_gap_deferred_analysis_and_guards_missing_image()
    test_open_review_revival_issue_single_and_no_duplicate()
    test_publish_revival_issue_full_flow()
    test_revival_end_to_end()
    test_open_review_revival_offered_twice_then_stops()
    test_publish_revival_analysis_batch_cap_defers_remainder()
    test_publish_revival_analysis_batch_seven_drafts_three_runs()
    test_publish_revival_mixed_news_and_analysis_batch()
    test_publish_revival_batch_member_fails_again_stays_offered()
    print("\n── setimage.apply_image يحافظ على وسم المسار (Issue #758) ──")
    test_setimage_apply_image_keeps_origin_badge()
    print("\n── اختيار عنوان غير افتراضي يعيد بناء البطاقة (Issue #760) ──")
    test_publish_builds_cards_at_approval()
    print("\n── إزاحة الشارة الثانية بعد شارة تصنيف حقيقية (Issue #954) ──")
    test_card_second_badge_offset_with_nonempty_category()
    test_tall_card_layout_1161()
    test_title_kashida_1165()
    test_card_swap_1167()
    print("\n── بحث الصورة الاحتياطي بكلمات إنجليزية (image_query_en، Issue #941) ──")
    test_publish_card_search_term_from_image_query_en()
    print("\n── حارس temperature (Issue #373) ──")
    test_no_temperature_param()
    print("\n── نسبة إصابة الذاكرة المؤقتة في تقرير الكلفة (طلب المراجعة) ──")
    test_writer_usage_summary_cache_ratio()
    print("\n── سكربت قياس قنوات يوتيوب (Issue #619) ──")
    test_measure_channels()
    print("\n── سكربت اختبار الحجب من Actions (Issue #626) ──")
    test_actions_block_script()
    print("\n── إعداد بروكسي Webshare (Issue #629) ──")
    test_proxy_config()
    print("\n── مسار يوتيوب: الجمع (Issue #631) ──")
    test_reel_clip_probe()
    test_youtube_collect()
    print("\n── مسار يوتيوب: الاستخلاص (Issue #631) ──")
    test_youtube_extract()
    print("\n── مسار يوتيوب: مسارات مستودع البيانات الخاص (Issue #724) ──")
    test_youtube_data_repo_paths()
    print("\n── مسار يوتيوب: العنقدة (Issue #646) ──")
    test_youtube_cluster()
    print("\n── مسار يوتيوب: الكتابة (Issue #646) ──")
    test_youtube_article()
    print("\n── مسار يوتيوب: التوصيل (صورة + مسودة + مراجعة + نشر، Issue #676) ──")
    test_youtube_publish()
    print("\n── مقال تحليلي بلا صورة حرة: صورة خبر عن الموضوع (Issue #1095) ──")
    test_youtube_image_news_photo()
    print("\n── سلّم الصورة: الناشر ← خبر ← حرة (Issue #1123) ──")
    test_image_ladder_order()
    test_youtube_meta_probe()
    test_gemini_probe()
    test_gemini_reel_probe()
    test_meta_script_client()
    test_meta_topics()
    test_meta_topics_chapters()
    test_meta_topics_selection()
    test_meta_notify_remaining()
    test_meta_qa_plan_fallback_1900()
    test_meta_video_coverage_1916()
    test_meta_qa()
    test_meta_qa_gemini()
    test_meta_qa_table()
    test_meta_qa_in_flight()
    test_meta_reel_points()
    test_reel_1850_fixes()
    test_reel_1856_fixes()
    test_meta_original_search()
    test_tts_elevenlabs()
    test_reel_country_terms()
    test_reel_context_clips()
    test_meta_frame_condense()
    test_meta_frame_truncation_1885()
    test_reel_cost_cut()
    test_meta_verify()
    test_reel_hollow_1890()
    test_reel_1895_fixes()
    test_meta_answers_analysts_1904()
    test_meta_verify_deadline_1904()
    test_meta_verify_sections_0712()
    test_meta_verify_progress_2108()
    test_reel_map_autodetect_clash_json()
    test_meta_actor_originals_1868()
    test_reel_scenario_fallbacks_1313()
    test_reel_context_beats_1313b()
    test_reel_like_bar_1313c()
    test_reel_1913_fixes()
    test_reel_1913b_fixes()
    test_reel_follow_identity_c28()
    test_reel_render_budget_1922()
    test_reel_deadline_cache_1919()
    test_reel_skip_bad_clip_1919()
    test_reel_continuous_bg_2011()
    test_reel_dubbed_actor_2011()
    test_reel_orphan_question_2011()
    test_meta_qa_depth_1938()
    test_reel_auto_continue_1954()
    test_reel_offscreen_mapverify_2011()
    test_voice_probe_2011()
    test_narrator_voices_2111()
    test_reel_tone_hook_2111b()
    test_reel_download_watchdog_2211()
    test_reel_follow_fragmented_2211()
    test_reel_breath_pauses_2211()
    test_reel_figures_map_drift_2211()
    test_meta_echo_2311()
    test_meta_echo_1988()
    test_meta_echo_units_2005()
    test_reel_crop_recenter_2007()
    test_meta_echo_pair_2511()
    test_meta_echo_masters_2511()
    test_reel_notes_2020()
    test_reel_offscreen_witness_2020()
    test_reel_speech_edges_2116()
    test_reel_last_word_kept_0912()
    test_reel_lux_window_0912()
    test_reel_sfx_0912()
    test_reel_sfx_mix_0912()
    test_reel_sfx_designed_0912()
    test_reel_spark_0912()
    test_meta_context_repeat_2116()
    test_reel_footage_bg_2116()
    test_reel_notes_2116()
    test_gemini_safety_2121()
    test_meta_retry_failed_videos_2121()
    test_reel_notes_2027()
    test_reel_notes_2031()
    test_reel_notes_2039()
    test_reel_notes_2044()
    test_reel_taa_marbuta_2711()
    test_reel_context_rebuild_2811()
    test_reel_cartoon_scene_2811()
    test_reel_cartoon_exclusive_2101()
    test_reel_cartoon_reading_2054()
    test_reel_cartoon_safe_2059()
    test_reel_cartoon_always_0312()
    test_reel_cartoon_brief_0912()
    test_cartoon_bg_fallback_2150()
    test_reel_ukraine_0912()
    test_reel_retention_1012()
    test_reel_resources_1012()
    test_reel_ffmpeg_guard_172()
    test_reel_separate_audio_172()
    test_reel_panel_segments_173()
    test_reel_job_start_177()
    test_reel_join_frames_178()
    test_reel_corner_logo_1712()
    test_reel_voice_card_1012()
    test_cartoon_title_ideas_0912()
    test_reel_notes_0912()
    test_collect_keep_dirs_0412()
    test_reel_face_redo_map_box_0412()
    test_reel_wide_tashkeel_0812()
    test_reel_same_person_model_0412()
    test_library_speaker_proof_0712()
    test_library_audit_0712()
    test_clip_drops_1991()
    test_llm_default_client_2511()
    test_foreign_name_waqf_2511()
    test_reel_map_tour_2511()
    test_reel_quote_2311()
    test_reel_cartoon_2311()
    test_reel_notes_2013()
    test_meta_original_native_2211()
    test_reel_clash_1929()
    test_reel_question_wording_1313d()
    test_reel_timeline_clash_1881()
    test_reel_fail_reselect_1881()
    test_meta_script()
    test_youtube_channel_handles()
    print("\n── وحدة المراحل المشتركة stages.py (Issue #1180) ──")
    test_stages_module()
    print("\n── قضايا المرحلتين 2 و3 بالوحدة المشتركة: بناء ← تعليم ← استهلاك (Issue #1182) ──")
    test_stages_2_3_pipeline()
    print("\n── العودة إلى الترشيح go1 وإصلاح رابط الصورة الفاشل (Issue #1184) ──")
    test_stage1_return_pipeline()
    print("\n── مسار التحليل في المرحلتين 2 و3 وgo1 إلى ترشيح التحليل (Issue #1187) ──")
    test_analysis_stages_pipeline()
    print("\n── المرحلة 1 بالوحدة المشتركة: قضيتا الترشيح، القراءة، وصورة الترشيح (Issue #1190) ──")
    test_stage1_unified_pipeline()
    print("\n── حالات مرجعية (golden) للحُرّاس التحريرية (Issue #893) ──")
    test_guards_golden()
    print("\n── حارس false لمسار «هام» على الأنبوب كاملًا (Issue #1194) ──")
    test_important_false_guard()
    print("\n── حارس الكتابة لمسار «هام» g36–g39 (Issue #1221) ──")
    test_important_write_guards()
    print("\n── حارس «هام»: ثلاثة أقسام g66–g75 (Issue #1282) ──")
    test_important_1282_guards()
    print("\n── حارس «هام»: مصادرنا وحدها وموقع الجهة والمصدر الواحد g76–g82 (Issue #1288) ──")
    test_important_1288_guards()
    print("\n── حارس «هام»: الخبر الرئيسي والتصحيح القديم وتنظيف القوائم ونسبة الأحكام g83–g87 (Issue #1291) ──")
    test_important_1291_guards()
    print("\n── «هام»: ثلاثة منشورات حول الخبر الرئيسي g88–g94 (Issue #1293) ──")
    test_important_1293_guards()
    print("\n── «هام»: الاقتباس الموحّد والتحويل وأثر المحاولة الفاشلة g95–g99 (Issue #1298) ──")
    test_important_1298_guards()
    print("\n── «هام»: لا يسقط منشور إلا بلا وقائع g100–g106 (Issue #1304) ──")
    test_important_1304_guards()
    print("\n── «هام»: منشورات على الموضوع g107–g114 (Issue #1309) ──")
    test_important_1309_guards()
    test_important_1316_guards()
    test_important_h7_guards()
    print("\n── توحيد الأسماء: الرمز الوسيط لا يفسد الأرقام g115 (Issue #1315) ──")
    test_names_placeholder_guards()
    print("\n── حارس تدقيق أسماء الأشخاص g52–g56 (Issue #1252) ──")
    test_names_audit_guards()
    print('\n── حارس محاذاة تدقيق الأسماء g123–g127 (Issue #1322) ──')
    test_names_audit_1322_guards()
    print("\n── المحرر الأخير لمقالات التحليل g128–g140 (Issue #1326) ──")
    test_analysis_editor_guards()
    print("\n── المحرر الأخير المشترك و«هام» g141–g150 (Issue #1331) ──")
    test_editor_shared_1327_guards()
    print("\n── المحرر الأخير لمسارَي الأخبار والرادار g151–g158 (Issue #1334) ──")
    test_editor_news_breaking_guards()
    print("\n── هيكل مقال/ريل في التحليل وإزالة ريل الأخبار القديم g159–g168 (Issue #1336) ──")
    test_reel_structure_guards()
    print("\n── كاتب سيناريو الريل وعرضه وقراءته ومحرره g169–g180 (Issue #1338) ──")
    test_reel_script_guards()
    test_reel_speaker_audit_guards()
    test_reel_identity_r2c_guards()
    print("\n── قياس الريل قبل التركيب g181 (Issue #1347) ──")
    test_reel_probe_r3a_guards()
    test_reel_tts_r3a3_guards()
    print("\n── تركيب الريل mp4 بلا نشر (Issue #1381، R3b-1) ──")
    test_reel_render_r3b1_guards()
    test_face_detection_f1_guards()
    test_reel_lowerthird_f1b_guards()
    test_reel_script_r2d_guards()
    test_analysis_go1_reopen_guards()
    test_reel_render_r3b1c_guards()
    test_reel_transitions_r3b1d_guards()
    test_reel_typewriter_r3b2a_guards()
    test_reel_no_partial_r3b2a2_guards()
    test_reel_clip_streams_r3b2a3_guards()
    test_reel_cover_auto_r3b2a4_guards()
    test_reel_background_r3b2b_guards()
    test_reel_music_r3b2c_guards()
    test_llm_haiku55_guards()
    test_reel_text_r5a_guards()
    test_speed_t1_guards()
    test_analysis_attribution_guards()
    test_reel_r5a2_guards()
    test_reel_speaker_r5b_guards()
    test_reel_hook_r5c1_guards()
    test_reel_speaker_vision_r5b2_guards()
    test_reel_speaker_gesture_r5b3_guards()
    test_reel_truncation_r5e_guards()
    test_reel_clip_fallback_r5f_guards()
    test_reel_hook_search_r5c2_guards()
    test_reel_fonts_r5g_guards()
    test_reel_hook_script_r5c3_guards()
    test_reel_narration_bg_r5d1_guards()
    test_reel_chyron_name_kind_r5b4_guards()
    test_reel_broll_r5d2_guards()
    test_reel_script_keys_r5d3_guards()
    test_reel_review_r4a_guards()
    test_reel_publish_r4b_guards()
    test_w1_per_candidate_issue_guards()
    test_w3_reopened_selection_guards()
    test_w2a_return_to_selection_guards()
    test_w2b_back_from_final_review_guards()
    test_w4_reel_autorender_guards()
    test_r4d_reel_block_guards()
    test_reel_quote_outro_r5h_guards()
    test_reel_open_p1a_guards()
    test_reel_closing_p1a2_guards()
    test_reel_hook_strong_p1b_guards()
    test_reel_script_v2_p2a_guards()
    test_reel_qcard_p2b_guards()
    test_reel_panel_p2c1_guards()
    test_reel_panel_p2c2_guards()
    test_reel_r6_guards()
    test_timestamps_t1a_guards()
    test_timestamps_t1b_guards()
    test_reel_long_l1_guards()
    test_w5_render_dispatch_after_push_guards()
    test_reel_debate_fit_r7_guards()
    test_reel_transcript_r8_guards()
    test_reel_speaker_q1_guards()
    test_reel_context_broll_q2_guards()
    test_reel_lower_graphics_q3_guards()
    test_editor_revise_e1_guards()
    test_reel_perspectives_q4_guards()
    test_reel_faithful_q5_guards()
    test_reel_thought_span_q6_guards()
    test_reel_subject_q7_guards()
    test_reel_retry_condense_q8_guards()
    test_reel_persian_editor_retry_q9_guards()
    test_reel_approx_host_sorry_q10_guards()
    test_reel_chyron_verified_q11_guards()
    test_reel_roster_attribution_q12_guards()
    test_reel_exact_q13_guards()
    test_reel_exact_q13b_guards()
    test_reel_face_check_q14_guards()
    test_reel_roster_host_q15_guards()
    test_reel_roster_cache_q16_guards()
    test_speaker_map_s0_guards()
    test_reel_speaker_map_s4_guards()
    test_reel_gemini_speaker_guards()
    test_reel_clause_lines_guards()
    test_reel_band_inline_guards()
    test_reel_logo_motion_guards()
    test_reel_band_channel_latin_guards()
    test_reel_band_orientation_guards()
    test_reel_band_latin_gold_guards()
    test_reel_context_words_guards()
    test_reel_cost_ledger_guards()
    test_reel_clash_hook_guards()
    test_reel_bg_track_guards()
    test_reel_bg_loop_guards()
    test_reel_bg_trend_guards()
    test_reel_exact_fuzzy_s7_guards()
    test_reel_place_file_s8_guards()
    test_reel_map_consistency_s9_guards()
    test_reel_fb_safe_s10_guards()
    test_reel_rerender_stale_s11_guards()
    test_reel_no_credits_s12_guards()
    test_reel_r14_guards()
    test_reel_band_attach_s13_guards()
    test_youtube_bites_v0_guards()
    test_youtube_bites_v0b_guards()
    test_youtube_bites_v0c_guards()
    test_youtube_transcripts_v1_guards()
    test_reel_only_selection_v3_guards()
    test_reel_script_repair_v4_guards()
    test_reel_saved_transcript_v5_guards()
    test_reel_hormuz_fixes_guards()
    test_reel_bites_followups_guards()
    test_frozen_window_1756_guards()
    test_sentence_speaker_1758_guards()
    test_host_reads_quote_1758c_guards()
    test_end_check_batches_1763_guards()
    test_reel_fit_weak_headlines_guards()
    test_coherence_start_1770_guards()
    test_reel_round_logo_pause_guards()
    test_bite_audio_a_guards()
    test_clean_screen_text_1779_guards()
    test_reel_context_maps_guards()
    test_bites_health_guards()
    test_speaker_map_sections_guards()
    test_reel_code_picks_guards()
    test_bites_open_end_retry_guards()
    test_proxy_quota_stop_guards()
    test_collect_fetch_off_guards()
    test_first_comment_off_guards()
    test_reel_question_first_guards()
    test_bite_audio_sections_guards()
    test_names_n1_guards()
    test_analysis_attribution_pipeline()
    print("\n── تدقيق أسماء الأشخاص على الأنبوب: 🚀 والمرحلتان 2 و3 والتعلّم والعدّاد (Issue #1252) ──")
    test_names_audit_pipeline()
    test_names_audit_prevention_writer()
    test_names_audit_review_learning()
    test_names_audit_brave_counter()
    test_names_audit_other_sites()
    print("\n── مسار «هام»: الحَكَم على النقاط، الأنبوب كاملًا (Issue #1194) ──")
    test_important_pipeline()
    print("\n── «هام»: التفكيك الخاص والبحث الجامع وBrave (Issue #1198) ──")
    test_important_search_and_extract()
    test_important_same_event_and_excerpts()
    test_important_1203()
    test_important_1205()
    test_important_1207()
    test_important_1210()
    test_important_1212()
    test_important_1214()
    test_important_1217()
    print("\n── «هام»: القراءة والكتابة بحسب الحكم والمرحلتان 2 و3 وgo1 (Issue #1221) ──")
    test_important_1221()
    test_important_1225()
    test_important_1229()
    test_important_1233()
    test_important_1282()

    print(f"\n{'═' * 50}\nنجح {len(PASSED)} · فشل {len(FAILED)}")
    if FAILED:
        print("الفاشل: " + "، ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
