from django.db import models


class Module(models.Model):
    """Module belongs to a Course"""
    course = models.ForeignKey(
        "academics.Course",
        on_delete=models.CASCADE,
        related_name="modules"
    )
    title = models.CharField(max_length=255)
    description = models.TextField(null=True, blank=True)
    
    # Ordering within the course
    order = models.IntegerField(default=0, help_text="Order within the course")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['order', '-created_at']
        verbose_name = "Module"
        verbose_name_plural = "Modules"
        unique_together = [['course', 'order']]
    
    def __str__(self):
        return f"{self.course.title} - {self.title}"


class CourseContent(models.Model):
    """Content items within a Module"""
    
    CONTENT_TYPE_CHOICES = [
        ('video', 'Video'),
        ('text', 'Text'),
        ('quiz', 'Quiz'),
        ('assignment', 'Assignment'),
        ('exam', 'Exam'),
    ]
    
    module = models.ForeignKey(
        Module,
        on_delete=models.CASCADE,
        related_name="contents"
    )
    title = models.CharField(max_length=255)
    content_type = models.CharField(
        max_length=20,
        choices=CONTENT_TYPE_CHOICES,
        default='text'
    )
    content = models.TextField(
        null=True,
        blank=True,
        help_text="Text content or description"
    )
    file_url = models.CharField(
        max_length=500,
        null=True,
        blank=True,
        help_text="URL to video, PDF, audio file, or external link"
    )
    duration_minutes = models.IntegerField(
        null=True,
        blank=True,
        help_text="Duration in minutes (for video/audio)" 
    )
    
    # Ordering within the module
    order = models.IntegerField(default=0, help_text="Order within the module")
    
    is_free = models.BooleanField(
        default=False,
        help_text="Whether this content is free to access"
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['order', '-created_at']
        verbose_name = "Course Content"
        verbose_name_plural = "Course Contents"
        unique_together = [['module', 'order']]
    
    def __str__(self):
        return f"{self.module.title} - {self.title}"

