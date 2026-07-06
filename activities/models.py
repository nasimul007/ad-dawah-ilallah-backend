from django.db import models

class Activity(models.Model):
    title = models.CharField(max_length=255)
    content = models.TextField(blank=True, null=True)
    cover_pic = models.CharField(max_length=500, blank=True, null=True)
    date = models.DateField()
    is_published = models.BooleanField(default=False)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'activities'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return self.title
