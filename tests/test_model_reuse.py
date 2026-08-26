import sys
from types import SimpleNamespace

from x_influencer_discovery.embeddings import LocalEmbeddingMatcher
from x_influencer_discovery.llm import ProfileClassifier
from x_influencer_discovery.models import CountValue, XProfile


class _Vector:
    def __init__(self, value):
        self.value = value

    def __matmul__(self, other):
        return self.value * other.value


def test_embedding_matcher_loads_its_model_once_across_multiple_batches(monkeypatch):
    class FakeSentenceTransformer:
        instances = []

        def __init__(self, model_name, **kwargs):
            self.model_name = model_name
            self.kwargs = kwargs
            self.instances.append(self)

        def encode(self, value, **_kwargs):
            if isinstance(value, list):
                return [_Vector(0.5) for _ in value]
            return _Vector(0.8)

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=FakeSentenceTransformer),
    )
    matcher = LocalEmbeddingMatcher(enabled=True, model_name="test-model")

    assert matcher.strict_document_similarities("marketing", {"first": "first document"}) == {"first": 0.4}
    assert matcher.strict_document_similarities("marketing", {"second": "second document"}) == {"second": 0.4}
    assert len(FakeSentenceTransformer.instances) == 1


def test_openai_profile_classifier_creates_its_client_once_across_multiple_batches(monkeypatch):
    class FakeResponses:
        def create(self, **_kwargs):
            return SimpleNamespace(output_text='{"janedoe":"person_name"}')

    class FakeOpenAI:
        instances = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.responses = FakeResponses()
            self.instances.append(self)

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=FakeOpenAI))
    classifier = ProfileClassifier(api_key="test-key")
    profile = XProfile(
        name="Jane Doe",
        handle="janedoe",
        profile_url="https://x.com/janedoe",
        bio="Marketing strategist",
        followers=CountValue("12K", 12_000),
    )

    assert classifier.classify_profiles([profile]) == {"janedoe": "person_name"}
    assert classifier.classify_profiles([profile]) == {"janedoe": "person_name"}
    assert len(FakeOpenAI.instances) == 1
