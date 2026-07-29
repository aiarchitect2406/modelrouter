"""Semantic caching using Firestore Vector Search.

Generates embeddings using Gemini and searches Firestore for similar prompts
to reduce cost and latency for repetitive queries.
"""

import math
import logging
from typing import Optional
from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google import genai

logger = logging.getLogger(__name__)

class SemanticCache:
    """Handles lookup and storage of prompt-response pairs in Firestore."""

    def __init__(self, project: str, region: str):
        self.db = firestore.Client(project=project)
        self.collection_name = "semantic_cache"
        self.client = genai.Client(vertexai=True, project=project, location=region)
        # Using text-embedding-004 as standard Vertex embedding model
        self.embedding_model = "text-embedding-004"

    def _get_embedding(self, text: str) -> list[float]:
        """Generate embedding using GenAI SDK."""
        response = self.client.models.embed_content(
            model=self.embedding_model,
            contents=text,
        )
        # The SDK returns a list of embeddings
        return response.embeddings[0].values

    def lookup(self, prompt: str, threshold: float = 0.95) -> Optional[str]:
        """Find a similar prompt in cache and return response if above threshold."""
        try:
            query_vector = self._get_embedding(prompt)
            
            collection = self.db.collection(self.collection_name)
            # Find top nearest neighbor
            docs = collection.find_nearest(
                vector_field="embedding",
                query_vector=Vector(query_vector),
                distance_measure=DistanceMeasure.COSINE,
                limit=1
            ).stream()
            
            for doc in docs:
                data = doc.to_dict()
                cached_response = data.get("response")
                cached_embedding = data.get("embedding")
                
                # Firestore returns Vector objects, we need the list of floats
                if hasattr(cached_embedding, "value"):
                    v2 = cached_embedding.value
                elif isinstance(cached_embedding, list):
                    v2 = cached_embedding
                else:
                    continue
                    
                # Calculate cosine similarity in Python to enforce threshold
                sim = self._cosine_similarity(query_vector, v2)
                if sim >= threshold:
                    logger.info("Semantic cache hit! Similarity: %f", sim)
                    return cached_response
                else:
                    logger.info("Semantic cache miss. Closest match similarity: %f", sim)
                
        except Exception as e:
            err_msg = str(e)
            if "vector index" in err_msg.lower() or "400" in err_msg:
                logger.warning("Semantic cache lookup skipped (Firestore vector index missing or building): %s", err_msg)
            else:
                logger.warning("Semantic cache lookup failed: %s", e)
        return None

    def store(self, prompt: str, response: str):
        """Store prompt, response, and embedding in Firestore."""
        try:
            embedding = self._get_embedding(prompt)
            doc_ref = self.db.collection(self.collection_name).document()
            doc_ref.set({
                "prompt": prompt,
                "response": response,
                "embedding": Vector(embedding),
                "timestamp": firestore.SERVER_TIMESTAMP
            })
            logger.info("Stored response in semantic cache.")
        except Exception as e:
            logger.warning("Failed to store in semantic cache: %s", e)

    def _cosine_similarity(self, v1: list[float], v2: list[float]) -> float:
        """Calculate cosine similarity between two vectors."""
        dot = sum(a * b for a, b in zip(v1, v2))
        norm1 = math.sqrt(sum(a * a for a in v1))
        norm2 = math.sqrt(sum(b * b for b in v2))
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return dot / (norm1 * norm2)
