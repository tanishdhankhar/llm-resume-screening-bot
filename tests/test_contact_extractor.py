from app.utils.contact_extractor import extract_contact_info

SAMPLE_RESUME = """Jane Doe
Software Engineer

Email: jane.doe@example.com
Phone: +1-415-555-0134
linkedin.com/in/janedoe
github.com/janedoe

EXPERIENCE
...
"""


class TestExtractContactInfo:
    def test_extracts_email(self):
        result = extract_contact_info(SAMPLE_RESUME)
        assert result["email"] == "jane.doe@example.com"

    def test_extracts_phone(self):
        result = extract_contact_info(SAMPLE_RESUME)
        assert result["phone"] is not None
        assert "555" in result["phone"]

    def test_builds_a_well_formed_linkedin_url(self):
        # Regression test: this field used to be built with a broken f-string
        # (`f"<https://{linkedins>[0]}"`) that compared a list to a list instead
        # of indexing it, and was never actually wired into the app to notice.
        result = extract_contact_info(SAMPLE_RESUME)
        assert result["linkedin"] == "https://linkedin.com/in/janedoe"

    def test_builds_a_well_formed_github_url(self):
        result = extract_contact_info(SAMPLE_RESUME)
        assert result["github"] == "https://github.com/janedoe"

    def test_extracts_name_from_top_of_resume(self):
        result = extract_contact_info(SAMPLE_RESUME)
        assert result["name"] == "Jane Doe"

    def test_missing_fields_return_none_without_raising(self):
        result = extract_contact_info("Just some unrelated text with no contact info.")
        assert result["email"] is None
        assert result["phone"] is None
        assert result["linkedin"] is None
        assert result["github"] is None
